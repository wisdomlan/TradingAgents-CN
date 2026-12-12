"""
股票数据同步API路由
支持单个股票或批量股票的历史数据和财务数据同步
"""

from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks
from pydantic import BaseModel, Field

from app.routers.auth_db import get_current_user
from app.core.response import ok
from app.core.database import get_mongo_db
from app.services.stock_sync_task_service import (
    batch_sync_task_service,
    STATUS_RUNNING,
    STATUS_SUCCESS,
    STATUS_FAILED,
)
from app.worker.tushare_sync_service import get_tushare_sync_service
from app.worker.akshare_sync_service import get_akshare_sync_service
from app.worker.baostock_sync_service import get_baostock_sync_service
from app.worker.financial_data_sync_service import get_financial_sync_service
import logging
import asyncio
from datetime import datetime, timedelta

logger = logging.getLogger("webapi")

router = APIRouter(prefix="/api/stock-sync", tags=["股票数据同步"])


async def _sync_latest_to_market_quotes(symbol: str) -> None:
    """
    将 stock_daily_quotes 中的最新数据同步到 market_quotes

    智能判断逻辑：
    - 如果 market_quotes 中已有更新的数据（trade_date 更新），则不覆盖
    - 如果 market_quotes 中没有数据或数据较旧，则更新

    Args:
        symbol: 股票代码（6位）
    """
    db = get_mongo_db()
    symbol6 = str(symbol).zfill(6)

    # 从 stock_daily_quotes 获取最新数据
    latest_doc = await db.stock_daily_quotes.find_one(
        {"symbol": symbol6},
        sort=[("trade_date", -1)]
    )

    if not latest_doc:
        logger.warning(f"⚠️ {symbol6}: stock_daily_quotes 中没有数据")
        return

    historical_trade_date = latest_doc.get("trade_date")

    # 🔥 检查 market_quotes 中是否已有更新的数据
    existing_quote = await db.market_quotes.find_one({"code": symbol6})

    if existing_quote:
        existing_trade_date = existing_quote.get("trade_date")

        # 如果 market_quotes 中的数据日期更新或相同，则不覆盖
        if existing_trade_date and historical_trade_date:
            # 比较日期字符串（格式：YYYY-MM-DD 或 YYYYMMDD）
            existing_date_str = str(existing_trade_date).replace("-", "")
            historical_date_str = str(historical_trade_date).replace("-", "")

            if existing_date_str >= historical_date_str:
                # 🔥 日期相同或更新时，都不覆盖（避免用历史数据覆盖实时数据）
                logger.info(
                    f"⏭️ {symbol6}: market_quotes 中的数据日期 >= 历史数据日期 "
                    f"(market_quotes: {existing_trade_date}, historical: {historical_trade_date})，跳过覆盖"
                )
                return

    # 提取需要的字段
    quote_data = {
        "code": symbol6,
        "symbol": symbol6,
        "close": latest_doc.get("close"),
        "open": latest_doc.get("open"),
        "high": latest_doc.get("high"),
        "low": latest_doc.get("low"),
        "volume": latest_doc.get("volume"),  # 已经转换过单位
        "amount": latest_doc.get("amount"),  # 已经转换过单位
        "pct_chg": latest_doc.get("pct_chg"),
        "pre_close": latest_doc.get("pre_close"),
        "trade_date": latest_doc.get("trade_date"),
        "updated_at": datetime.utcnow()
    }

    # 🔥 日志：记录同步的成交量
    logger.info(
        f"📊 [同步到market_quotes] {symbol6} - "
        f"volume={quote_data['volume']}, amount={quote_data['amount']}, trade_date={quote_data['trade_date']}"
    )

    # 更新 market_quotes
    await db.market_quotes.update_one(
        {"code": symbol6},
        {"$set": quote_data},
        upsert=True
    )


def _extract_sync_error(sync_result: Dict[str, Any], default_msg: str) -> str:
    """
    从同步结果中提取可读的错误原因

    底层同步服务在失败时会在 errors 列表中记录每只股票的失败详情，
    这里取第一条作为整体错误信息返回给前端。
    """
    errors = sync_result.get("errors") or []
    if errors:
        first = errors[0]
        if isinstance(first, dict):
            detail = first.get("error") or first.get("message") or ""
            code = first.get("code") or first.get("symbol") or ""
            if detail and code:
                return f"{code}: {detail}"
            if detail:
                return str(detail)
        elif isinstance(first, str):
            return first

    # 兜底：检查 provider 的最近错误
    provider_error = sync_result.get("error")
    if provider_error:
        return str(provider_error)

    return default_msg


SUPPORTED_DATA_SOURCES = ["tushare", "akshare", "baostock"]

# BaoStock 日线最早可追溯到 1990-12-19，days 达到该上限即视为同步全部历史
BAOSTOCK_FULL_HISTORY_DAYS = 3650


def _validate_data_source(data_source: str) -> None:
    """校验数据源是否受支持"""
    if data_source not in SUPPORTED_DATA_SOURCES:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的数据源: {data_source}，可选: {', '.join(SUPPORTED_DATA_SOURCES)}"
        )


class SingleStockSyncRequest(BaseModel):
    symbol: str = Field(..., description="股票代码（6位）")
    sync_realtime: bool = Field(False, description="是否同步实时行情")
    sync_historical: bool = Field(True, description="是否同步历史数据")
    sync_financial: bool = Field(True, description="是否同步财务数据")
    sync_basic: bool = Field(False, description="是否同步基础数据")
    data_source: str = Field("tushare", description="数据源: tushare/akshare/baostock")
    days: int = Field(30, description="历史数据天数（BaoStock 日线设为3650即从1990-12-19同步全部）", ge=1, le=3650)


class BatchStockSyncRequest(BaseModel):
    """批量股票同步请求"""
    symbols: List[str] = Field(..., description="股票代码列表")
    sync_historical: bool = Field(True, description="是否同步历史数据")
    sync_financial: bool = Field(True, description="是否同步财务数据")
    sync_basic: bool = Field(False, description="是否同步基础数据")
    data_source: str = Field("tushare", description="数据源: tushare/akshare/baostock")
    days: int = Field(30, description="历史数据天数（BaoStock 日线设为3650即从1990-12-19同步全部）", ge=1, le=3650)


@router.post("/single")
async def sync_single_stock(
    request: SingleStockSyncRequest,
    background_tasks: BackgroundTasks,
    current_user: dict = Depends(get_current_user)
):
    """
    同步单个股票的历史数据、财务数据和实时行情

    - **symbol**: 股票代码（6位）
    - **sync_realtime**: 是否同步实时行情
    - **sync_historical**: 是否同步历史数据
    - **sync_financial**: 是否同步财务数据
    - **data_source**: 数据源（tushare/akshare）
    - **days**: 历史数据天数
    """
    try:
        _validate_data_source(request.data_source)
        logger.info(f"📊 开始同步单个股票: {request.symbol} (数据源: {request.data_source})")

        result = {
            "symbol": request.symbol,
            "realtime_sync": None,
            "historical_sync": None,
            "financial_sync": None,
            "basic_sync": None
        }

        # 同步实时行情
        if request.sync_realtime:
            try:
                realtime_debug = {
                    "requested_data_source": request.data_source,
                    "data_source_used": None,
                    "attempted_sources": [],
                    "primary_stats": None,
                    "fallback_stats": None,
                    "primary_error": None,
                    "fallback_error": None
                }

                # 🔥 单个股票实时行情同步：优先使用 AKShare（避免 Tushare 接口限制）
                actual_data_source = request.data_source
                if request.data_source in ("tushare", "baostock"):
                    # BaoStock 没有实时行情接口，也走 AKShare
                    logger.info(f"💡 单个股票实时行情同步，自动切换到 AKShare 数据源（{request.data_source} 不支持实时行情或存在接口限制）")
                    actual_data_source = "akshare"
                realtime_debug["data_source_used"] = actual_data_source
                realtime_debug["attempted_sources"].append(actual_data_source)

                if actual_data_source == "tushare":
                    service = await get_tushare_sync_service()
                elif actual_data_source == "akshare":
                    service = await get_akshare_sync_service()
                else:
                    raise ValueError(f"不支持的数据源: {actual_data_source}")

                # 同步实时行情（只同步指定的股票）
                realtime_result = await service.sync_realtime_quotes(
                    symbols=[request.symbol],
                    force=True  # 强制执行，跳过交易时间检查
                )
                realtime_debug["primary_stats"] = realtime_result
                if realtime_result.get("errors"):
                    realtime_debug["primary_error"] = realtime_result["errors"][0]

                # 🔥 如果 AKShare 同步失败，回退到 Tushare 全量同步
                if actual_data_source == "akshare" and realtime_result.get("success_count", 0) == 0:
                    logger.warning(f"⚠️ AKShare 同步失败，回退到 Tushare 全量同步")
                    logger.info(f"💡 Tushare 只支持全量同步，将同步所有股票的实时行情")
                    realtime_debug["attempted_sources"].append("tushare")

                    tushare_service = await get_tushare_sync_service()
                    if tushare_service:
                        # 使用 Tushare 全量同步（不指定 symbols，同步所有股票）
                        fallback_result = await tushare_service.sync_realtime_quotes(
                            symbols=None,  # 全量同步
                            force=True
                        )
                        realtime_debug["fallback_stats"] = fallback_result
                        if fallback_result.get("errors"):
                            realtime_debug["fallback_error"] = fallback_result["errors"][0]
                        realtime_result = fallback_result
                        logger.info(f"✅ Tushare 全量同步完成: 成功 {realtime_result.get('success_count', 0)} 只")
                    else:
                        logger.error(f"❌ Tushare 服务不可用，无法回退")
                        realtime_result["fallback_failed"] = True
                        realtime_debug["fallback_error"] = {"error": "Tushare 服务不可用，无法回退", "context": "fallback_unavailable"}

                success = realtime_result.get("success_count", 0) > 0

                # 🔥 如果切换了数据源，在消息中说明
                message = f"实时行情同步{'成功' if success else '失败'}"
                if request.data_source != actual_data_source:
                    message += "（已自动切换到 AKShare 数据源）"

                db = get_mongo_db()
                latest_quote = await db.market_quotes.find_one(
                    {"code": str(request.symbol).zfill(6)},
                    {"_id": 0, "code": 1, "trade_date": 1, "updated_at": 1, "close": 1}
                )

                result["realtime_sync"] = {
                    "success": success,
                    "message": message,
                    "data_source_used": actual_data_source,  # 🔥 返回实际使用的数据源
                    "attempted_sources": realtime_debug["attempted_sources"],
                    "primary_error": realtime_debug["primary_error"],
                    "fallback_error": realtime_debug["fallback_error"],
                    "market_quote_available": latest_quote is not None,
                    "market_quote_snapshot": latest_quote
                }
                logger.info(f"✅ {request.symbol} 实时行情同步完成: {success}")
                logger.info(
                    "📋 %s 实时行情同步详情: requested=%s, used=%s, attempted=%s, primary_error=%s, fallback_error=%s, market_quote_available=%s",
                    request.symbol,
                    request.data_source,
                    actual_data_source,
                    realtime_debug["attempted_sources"],
                    realtime_debug["primary_error"],
                    realtime_debug["fallback_error"],
                    latest_quote is not None,
                )

            except Exception as e:
                logger.error(f"❌ {request.symbol} 实时行情同步失败: {e}")
                result["realtime_sync"] = {
                    "success": False,
                    "error": str(e)
                }
        
        # 同步历史数据
        if request.sync_historical:
            try:
                if request.data_source in ("tushare", "akshare"):
                    if request.data_source == "tushare":
                        service = await get_tushare_sync_service()
                    else:
                        service = await get_akshare_sync_service()

                    # 计算日期范围
                    end_date = datetime.now().strftime('%Y-%m-%d')
                    start_date = (datetime.now() - timedelta(days=request.days)).strftime('%Y-%m-%d')

                    # 同步历史数据
                    hist_result = await service.sync_historical_data(
                        symbols=[request.symbol],
                        start_date=start_date,
                        end_date=end_date,
                        incremental=False
                    )
                elif request.data_source == "baostock":
                    # BaoStock：days >= 3650 时从 1990-12-19 同步全部日线
                    bs_service = await get_baostock_sync_service()
                    bs_stats = await bs_service.sync_historical_data_for_symbols(
                        symbols=[request.symbol],
                        days=request.days,
                        incremental=False
                    )
                    hist_result = {
                        "success_count": 1 if bs_stats.historical_records > 0 else 0,
                        "error_count": 0 if bs_stats.historical_records > 0 else 1,
                        "total_records": bs_stats.historical_records,
                        "errors": bs_stats.errors,
                    }
                else:
                    raise ValueError(f"不支持的数据源: {request.data_source}")

                result["historical_sync"] = {
                    "success": hist_result.get("success_count", 0) > 0,
                    "records": hist_result.get("total_records", 0),
                    "message": f"同步了 {hist_result.get('total_records', 0)} 条历史记录"
                }
                # 🔥 同步失败时把真实原因返回给前端（避免只显示"未知错误"）
                if not result["historical_sync"]["success"]:
                    error_detail = _extract_sync_error(hist_result, "历史数据同步失败")
                    result["historical_sync"]["error"] = error_detail
                    result["historical_sync"]["message"] = error_detail
                    logger.error(f"❌ {request.symbol} 历史数据同步未成功: {error_detail}")
                else:
                    logger.info(f"✅ {request.symbol} 历史数据同步完成: {hist_result.get('total_records', 0)} 条记录")

                # 🔥 同步最新历史数据到 market_quotes
                if hist_result.get("success_count", 0) > 0:
                    try:
                        await _sync_latest_to_market_quotes(request.symbol)
                        logger.info(f"✅ {request.symbol} 最新数据已同步到 market_quotes")
                    except Exception as e:
                        logger.warning(f"⚠️ {request.symbol} 同步到 market_quotes 失败: {e}")

                # 🔥 【已禁用】如果没有勾选实时行情，但在交易时间内，自动同步实时行情
                # 用户反馈：不希望自动同步实时行情，应该严格按照用户的选择
                # if not request.sync_realtime:
                #     from app.utils.trading_time import is_trading_time
                #     if is_trading_time():
                #         logger.info(f"📊 {request.symbol} 当前在交易时间内，自动同步实时行情")
                #         try:
                #             realtime_result = await service.sync_realtime_quotes(
                #                 symbols=[request.symbol],
                #                 force=True
                #             )
                #             if realtime_result.get("success_count", 0) > 0:
                #                 logger.info(f"✅ {request.symbol} 实时行情自动同步成功")
                #                 result["realtime_sync"] = {
                #                     "success": True,
                #                     "message": "实时行情自动同步成功（交易时间内）"
                #                 }
                #         except Exception as e:
                #             logger.warning(f"⚠️ {request.symbol} 实时行情自动同步失败: {e}")

            except Exception as e:
                logger.error(f"❌ {request.symbol} 历史数据同步失败: {e}")
                result["historical_sync"] = {
                    "success": False,
                    "error": str(e)
                }
        
        # 同步财务数据
        if request.sync_financial:
            try:
                financial_service = await get_financial_sync_service()
                
                # 同步财务数据
                fin_result = await financial_service.sync_single_stock(
                    symbol=request.symbol,
                    data_sources=[request.data_source]
                )
                
                success = fin_result.get(request.data_source, False)
                result["financial_sync"] = {
                    "success": success,
                    "message": "财务数据同步成功" if success else "财务数据同步失败"
                }
                logger.info(f"✅ {request.symbol} 财务数据同步完成: {success}")
                
            except Exception as e:
                logger.error(f"❌ {request.symbol} 财务数据同步失败: {e}")
                result["financial_sync"] = {
                    "success": False,
                    "error": str(e)
                }

        # 同步基础数据
        if request.sync_basic:
            try:
                # 🔥 同步单个股票的基础数据
                # 参考 basics_sync_service 的实现逻辑
                if request.data_source == "tushare":
                    from app.services.basics_sync import (
                        fetch_stock_basic_df,
                        find_latest_trade_date,
                        fetch_daily_basic_mv_map,
                        fetch_latest_roe_map,
                    )

                    db = get_mongo_db()
                    symbol6 = str(request.symbol).zfill(6)

                    # Step 1: 获取股票基础信息
                    stock_df = await asyncio.to_thread(fetch_stock_basic_df)
                    if stock_df is None or stock_df.empty:
                        result["basic_sync"] = {
                            "success": False,
                            "error": "Tushare 返回空数据"
                        }
                    else:
                        # 筛选出目标股票
                        stock_row = None
                        for _, row in stock_df.iterrows():
                            ts_code = row.get("ts_code", "")
                            if isinstance(ts_code, str) and ts_code.startswith(symbol6):
                                stock_row = row
                                break

                        if stock_row is None:
                            result["basic_sync"] = {
                                "success": False,
                                "error": f"未找到股票 {symbol6} 的基础信息"
                            }
                        else:
                            # Step 2: 获取最新交易日和财务指标
                            latest_trade_date = await asyncio.to_thread(find_latest_trade_date)
                            daily_data_map = await asyncio.to_thread(fetch_daily_basic_mv_map, latest_trade_date)
                            roe_map = await asyncio.to_thread(fetch_latest_roe_map)

                            # Step 3: 构建文档（参考 basics_sync_service 的逻辑）
                            # 🔥 先获取当前时间，避免作用域问题
                            now_iso = datetime.utcnow().isoformat()

                            name = stock_row.get("name") or ""
                            area = stock_row.get("area") or ""
                            industry = stock_row.get("industry") or ""
                            market = stock_row.get("market") or ""
                            list_date = stock_row.get("list_date") or ""
                            ts_code = stock_row.get("ts_code") or ""

                            # 提取6位代码
                            if isinstance(ts_code, str) and "." in ts_code:
                                code = ts_code.split(".")[0]
                            else:
                                code = symbol6

                            # 判断交易所
                            if isinstance(ts_code, str):
                                if ts_code.endswith(".SH"):
                                    sse = "上海证券交易所"
                                elif ts_code.endswith(".SZ"):
                                    sse = "深圳证券交易所"
                                elif ts_code.endswith(".BJ"):
                                    sse = "北京证券交易所"
                                else:
                                    sse = "未知"
                            else:
                                sse = "未知"

                            # 生成 full_symbol
                            full_symbol = ts_code

                            # 提取财务指标
                            daily_metrics = {}
                            if isinstance(ts_code, str) and ts_code in daily_data_map:
                                daily_metrics = daily_data_map[ts_code]

                            # 市值转换（万元 -> 亿元）
                            total_mv_yi = None
                            circ_mv_yi = None
                            if "total_mv" in daily_metrics:
                                try:
                                    total_mv_yi = float(daily_metrics["total_mv"]) / 10000.0
                                except Exception:
                                    pass
                            if "circ_mv" in daily_metrics:
                                try:
                                    circ_mv_yi = float(daily_metrics["circ_mv"]) / 10000.0
                                except Exception:
                                    pass

                            # 构建文档
                            doc = {
                                "code": code,
                                "symbol": code,
                                "name": name,
                                "area": area,
                                "industry": industry,
                                "market": market,
                                "list_date": list_date,
                                "sse": sse,
                                "sec": "stock_cn",
                                "source": "tushare",
                                "updated_at": now_iso,
                                "full_symbol": full_symbol,
                            }

                            # 添加市值
                            if total_mv_yi is not None:
                                doc["total_mv"] = total_mv_yi
                            if circ_mv_yi is not None:
                                doc["circ_mv"] = circ_mv_yi

                            # 添加估值指标
                            for field in ["pe", "pb", "ps", "pe_ttm", "pb_mrq", "ps_ttm"]:
                                if field in daily_metrics:
                                    doc[field] = daily_metrics[field]

                            # 添加 ROE
                            if isinstance(ts_code, str) and ts_code in roe_map:
                                roe_val = roe_map[ts_code].get("roe")
                                if roe_val is not None:
                                    doc["roe"] = roe_val

                            # 添加交易指标
                            for field in ["turnover_rate", "volume_ratio"]:
                                if field in daily_metrics:
                                    doc[field] = daily_metrics[field]

                            # 添加股本信息
                            for field in ["total_share", "float_share"]:
                                if field in daily_metrics:
                                    doc[field] = daily_metrics[field]

                            # Step 4: 更新数据库
                            await db.stock_basic_info.update_one(
                                {"code": code, "source": "tushare"},
                                {"$set": doc},
                                upsert=True
                            )

                            result["basic_sync"] = {
                                "success": True,
                                "message": "基础数据同步成功"
                            }
                            logger.info(f"✅ {request.symbol} 基础数据同步完成")

                elif request.data_source == "akshare":
                    # 🔥 AKShare 数据源的基础数据同步
                    db = get_mongo_db()
                    symbol6 = str(request.symbol).zfill(6)

                    # 获取 AKShare 同步服务
                    service = await get_akshare_sync_service()

                    # 获取股票基础信息
                    basic_info = await service.provider.get_stock_basic_info(symbol6)

                    if basic_info:
                        # 转换为字典格式
                        if hasattr(basic_info, 'model_dump'):
                            basic_data = basic_info.model_dump()
                        elif hasattr(basic_info, 'dict'):
                            basic_data = basic_info.dict()
                        else:
                            basic_data = basic_info

                        # 确保必要字段
                        basic_data["code"] = symbol6
                        basic_data["symbol"] = symbol6
                        basic_data["source"] = "akshare"
                        basic_data["updated_at"] = datetime.utcnow().isoformat()

                        # 更新到数据库
                        await db.stock_basic_info.update_one(
                            {"code": symbol6, "source": "akshare"},
                            {"$set": basic_data},
                            upsert=True
                        )

                        result["basic_sync"] = {
                            "success": True,
                            "message": "基础数据同步成功"
                        }
                        logger.info(f"✅ {request.symbol} 基础数据同步完成 (AKShare)")
                    else:
                        result["basic_sync"] = {
                            "success": False,
                            "error": "未获取到基础数据"
                        }
                elif request.data_source == "baostock":
                    # 🔥 BaoStock 数据源的基础数据同步
                    db = get_mongo_db()
                    symbol6 = str(request.symbol).zfill(6)

                    service = await get_baostock_sync_service()
                    basic_info = await service.provider.get_stock_basic_info(symbol6)

                    if basic_info:
                        basic_info["code"] = symbol6
                        basic_info["symbol"] = symbol6
                        basic_info["source"] = "baostock"
                        basic_info["updated_at"] = datetime.utcnow().isoformat()

                        await db.stock_basic_info.update_one(
                            {"code": symbol6, "source": "baostock"},
                            {"$set": basic_info},
                            upsert=True
                        )

                        result["basic_sync"] = {
                            "success": True,
                            "message": "基础数据同步成功"
                        }
                        logger.info(f"✅ {request.symbol} 基础数据同步完成 (BaoStock)")
                    else:
                        result["basic_sync"] = {
                            "success": False,
                            "error": "未获取到基础数据"
                        }
                else:
                    result["basic_sync"] = {
                        "success": False,
                        "error": f"基础数据同步仅支持 Tushare/AKShare/BaoStock 数据源，当前数据源: {request.data_source}"
                    }

            except Exception as e:
                logger.error(f"❌ {request.symbol} 基础数据同步失败: {e}")
                result["basic_sync"] = {
                    "success": False,
                    "error": str(e)
                }

        # 判断整体是否成功
        overall_success = (
            (not request.sync_realtime or result["realtime_sync"].get("success", False)) and
            (not request.sync_historical or result["historical_sync"].get("success", False)) and
            (not request.sync_financial or result["financial_sync"].get("success", False)) and
            (not request.sync_basic or result["basic_sync"].get("success", False))
        )

        # 添加整体成功标志到结果中
        result["overall_success"] = overall_success

        logger.info("📋 单股同步汇总 %s: %s", request.symbol, result)

        return ok(
            data=result,
            message=f"股票 {request.symbol} 数据同步{'成功' if overall_success else '部分失败'}"
        )
        
    except Exception as e:
        logger.error(f"❌ 同步单个股票失败: {e}")
        raise HTTPException(status_code=500, detail=f"同步失败: {str(e)}")


@router.post("/batch")
async def sync_batch_stocks(
    request: BatchStockSyncRequest,
    background_tasks: BackgroundTasks,
    current_user: dict = Depends(get_current_user)
):
    """
    批量同步多个股票的历史数据和财务数据（异步任务模式）

    立即返回 task_id，同步在后台执行，避免长时间阻塞导致 HTTP 超时。
    使用 GET /api/stock-sync/task/{task_id} 轮询进度与结果。

    - **symbols**: 股票代码列表
    - **sync_historical**: 是否同步历史数据
    - **sync_financial**: 是否同步财务数据
    - **sync_basic**: 是否同步基础数据
    - **data_source**: 数据源（tushare/akshare）
    - **days**: 历史数据天数
    """
    try:
        _validate_data_source(request.data_source)
        logger.info(
            f"📊 收到批量同步请求: {len(request.symbols)} 只股票 (数据源: {request.data_source})"
        )

        # 校验：至少选择一种同步内容
        if not (request.sync_historical or request.sync_financial or request.sync_basic):
            raise HTTPException(status_code=400, detail="请至少选择一种同步内容")

        # 创建任务并立即返回，避免请求阻塞超时
        task_id = await batch_sync_task_service.create_task({
            "symbols": request.symbols,
            "sync_historical": request.sync_historical,
            "sync_financial": request.sync_financial,
            "sync_basic": request.sync_basic,
            "data_source": request.data_source,
            "days": request.days,
            "username": current_user.get("username"),
        })

        # 后台执行同步任务
        background_tasks.add_task(
            _run_batch_sync_task,
            task_id,
            request.model_dump(),
        )

        return ok(
            data={
                "task_id": task_id,
                "status": "pending",
                "total_symbols": len(request.symbols),
                "poll_url": f"/api/stock-sync/task/{task_id}",
            },
            message=f"批量同步任务已启动 (task_id: {task_id})，共 {len(request.symbols)} 只股票"
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"❌ 创建批量同步任务失败: {e}")
        raise HTTPException(status_code=500, detail=f"创建批量同步任务失败: {str(e)}")


async def _run_batch_sync_task(task_id: str, params: Dict[str, Any]) -> None:
    """
    后台执行批量同步任务（由 BackgroundTasks 调用）

    Args:
        task_id: 任务ID
        params: 同步参数字典
    """
    symbols: List[str] = params.get("symbols", [])
    sync_historical: bool = params.get("sync_historical", False)
    sync_financial: bool = params.get("sync_financial", False)
    sync_basic: bool = params.get("sync_basic", False)
    data_source: str = params.get("data_source", "tushare")
    days: int = params.get("days", 30)

    total_symbols = len(symbols)
    # 各阶段权重：历史 / 财务 / 基础
    stages = []
    if sync_historical:
        stages.append("historical")
    if sync_financial:
        stages.append("financial")
    if sync_basic:
        stages.append("basic")
    stage_weight = 100.0 / len(stages) if stages else 100.0

    def stage_progress(stage_index: int, ratio: float) -> int:
        """计算整体进度百分比"""
        return int((stage_index * stage_weight) + (ratio * stage_weight))

    result: Dict[str, Any] = {
        "total": total_symbols,
        "symbols": symbols,
        "historical_sync": None,
        "financial_sync": None,
        "basic_sync": None,
    }

    await batch_sync_task_service.update_progress(
        task_id, 0, f"任务开始执行，共 {total_symbols} 只股票", status=STATUS_RUNNING
    )

    try:
        # ---------- 1. 同步历史数据 ----------
        if sync_historical:
            await batch_sync_task_service.update_progress(
                task_id, stage_progress(0, 0), "正在同步历史行情数据..."
            )
            try:
                if data_source in ("tushare", "akshare"):
                    if data_source == "tushare":
                        service = await get_tushare_sync_service()
                    else:
                        service = await get_akshare_sync_service()

                    end_date = datetime.now().strftime('%Y-%m-%d')
                    start_date = (datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d')

                    hist_result = await service.sync_historical_data(
                        symbols=symbols,
                        start_date=start_date,
                        end_date=end_date,
                        incremental=False
                    )
                elif data_source == "baostock":
                    # BaoStock：days >= 3650 时从 1990-12-19 同步全部日线
                    bs_service = await get_baostock_sync_service()
                    bs_stats = await bs_service.sync_historical_data_for_symbols(
                        symbols=symbols,
                        days=days,
                        incremental=False
                    )
                    hist_result = {
                        "success_count": len(symbols) if bs_stats.historical_records > 0 else 0,
                        "error_count": 0 if bs_stats.historical_records > 0 else len(symbols),
                        "total_records": bs_stats.historical_records,
                        "errors": bs_stats.errors,
                    }
                else:
                    raise ValueError(f"不支持的数据源: {data_source}")

                result["historical_sync"] = {
                    "success_count": hist_result.get("success_count", 0),
                    "error_count": hist_result.get("error_count", 0),
                    "total_records": hist_result.get("total_records", 0),
                    "message": f"成功同步 {hist_result.get('success_count', 0)}/{total_symbols} 只股票，共 {hist_result.get('total_records', 0)} 条记录"
                }
                logger.info(f"✅ 批量历史数据同步完成: {hist_result.get('success_count', 0)}/{total_symbols}")

            except Exception as e:
                logger.error(f"❌ 批量历史数据同步失败: {e}")
                result["historical_sync"] = {
                    "success_count": 0,
                    "error_count": total_symbols,
                    "error": str(e)
                }

        # ---------- 2. 同步财务数据 ----------
        if sync_financial:
            await batch_sync_task_service.update_progress(
                task_id, stage_progress(len(stages[:stages.index('financial')]), 0),
                "正在同步财务数据..."
            )
            try:
                financial_service = await get_financial_sync_service()

                fin_results = await financial_service.sync_financial_data(
                    symbols=symbols,
                    data_sources=[data_source],
                    batch_size=10
                )

                source_stats = fin_results.get(data_source)
                if source_stats:
                    result["financial_sync"] = {
                        "success_count": source_stats.success_count,
                        "error_count": source_stats.error_count,
                        "total_symbols": source_stats.total_symbols,
                        "message": f"成功同步 {source_stats.success_count}/{source_stats.total_symbols} 只股票的财务数据"
                    }
                else:
                    result["financial_sync"] = {
                        "success_count": 0,
                        "error_count": total_symbols,
                        "message": "财务数据同步失败"
                    }

                logger.info(f"✅ 批量财务数据同步完成: {result['financial_sync']['success_count']}/{total_symbols}")

            except Exception as e:
                logger.error(f"❌ 批量财务数据同步失败: {e}")
                result["financial_sync"] = {
                    "success_count": 0,
                    "error_count": total_symbols,
                    "error": str(e)
                }

        # ---------- 3. 同步基础数据 ----------
        if sync_basic:
            await batch_sync_task_service.update_progress(
                task_id, stage_progress(len(stages[:stages.index('basic')]), 0),
                "正在同步基础数据..."
            )
            try:
                # 🔥 批量同步基础数据
                # 注意：基础数据同步支持 Tushare 和 AKShare 数据源
                if data_source == "tushare":
                    from tradingagents.dataflows.providers.china.tushare import TushareProvider

                    tushare_provider = TushareProvider()
                    if tushare_provider.is_available():
                        success_count = 0
                        error_count = 0

                        for symbol in symbols:
                            try:
                                basic_info = await tushare_provider.get_stock_basic_info(symbol)

                                if basic_info:
                                    # 保存到 MongoDB
                                    db = get_mongo_db()
                                    symbol6 = str(symbol).zfill(6)

                                    # 添加必要字段
                                    basic_info["code"] = symbol6
                                    basic_info["source"] = "tushare"
                                    basic_info["updated_at"] = datetime.utcnow()

                                    await db.stock_basic_info.update_one(
                                        {"code": symbol6, "source": "tushare"},
                                        {"$set": basic_info},
                                        upsert=True
                                    )

                                    success_count += 1
                                    logger.info(f"✅ {symbol} 基础数据同步成功")
                                else:
                                    error_count += 1
                                    logger.warning(f"⚠️ {symbol} 未获取到基础数据")
                            except Exception as e:
                                error_count += 1
                                logger.error(f"❌ {symbol} 基础数据同步失败: {e}")

                        result["basic_sync"] = {
                            "success_count": success_count,
                            "error_count": error_count,
                            "total_symbols": total_symbols,
                            "message": f"成功同步 {success_count}/{total_symbols} 只股票的基础数据"
                        }
                        logger.info(f"✅ 批量基础数据同步完成: {success_count}/{total_symbols}")
                    else:
                        result["basic_sync"] = {
                            "success_count": 0,
                            "error_count": total_symbols,
                            "error": "Tushare 数据源不可用"
                        }
                elif data_source == "akshare":
                    # 🔥 AKShare 数据源的批量基础数据同步
                    db = get_mongo_db()
                    service = await get_akshare_sync_service()
                    success_count = 0
                    error_count = 0

                    for symbol in symbols:
                        try:
                            basic_info = await service.provider.get_stock_basic_info(symbol)

                            if basic_info:
                                # 转换为字典格式
                                if hasattr(basic_info, 'model_dump'):
                                    basic_data = basic_info.model_dump()
                                elif hasattr(basic_info, 'dict'):
                                    basic_data = basic_info.dict()
                                else:
                                    basic_data = basic_info

                                symbol6 = str(symbol).zfill(6)
                                basic_data["code"] = symbol6
                                basic_data["symbol"] = symbol6
                                basic_data["source"] = "akshare"
                                basic_data["updated_at"] = datetime.utcnow().isoformat()

                                await db.stock_basic_info.update_one(
                                    {"code": symbol6, "source": "akshare"},
                                    {"$set": basic_data},
                                    upsert=True
                                )

                                success_count += 1
                                logger.info(f"✅ {symbol} 基础数据同步成功 (AKShare)")
                            else:
                                error_count += 1
                                logger.warning(f"⚠️ {symbol} 未获取到基础数据 (AKShare)")
                        except Exception as e:
                            error_count += 1
                            logger.error(f"❌ {symbol} 基础数据同步失败 (AKShare): {e}")

                    result["basic_sync"] = {
                        "success_count": success_count,
                        "error_count": error_count,
                        "total_symbols": total_symbols,
                        "message": f"成功同步 {success_count}/{total_symbols} 只股票的基础数据"
                    }
                    logger.info(f"✅ 批量基础数据同步完成(AKShare): {success_count}/{total_symbols}")
                elif data_source == "baostock":
                    # 🔥 BaoStock 数据源的批量基础数据同步
                    db = get_mongo_db()
                    service = await get_baostock_sync_service()
                    success_count = 0
                    error_count = 0

                    for symbol in symbols:
                        try:
                            basic_info = await service.provider.get_stock_basic_info(symbol)

                            if basic_info:
                                symbol6 = str(symbol).zfill(6)
                                basic_info["code"] = symbol6
                                basic_info["symbol"] = symbol6
                                basic_info["source"] = "baostock"
                                basic_info["updated_at"] = datetime.utcnow().isoformat()

                                await db.stock_basic_info.update_one(
                                    {"code": symbol6, "source": "baostock"},
                                    {"$set": basic_info},
                                    upsert=True
                                )

                                success_count += 1
                                logger.info(f"✅ {symbol} 基础数据同步成功 (BaoStock)")
                            else:
                                error_count += 1
                                logger.warning(f"⚠️ {symbol} 未获取到基础数据 (BaoStock)")
                        except Exception as e:
                            error_count += 1
                            logger.error(f"❌ {symbol} 基础数据同步失败 (BaoStock): {e}")

                    result["basic_sync"] = {
                        "success_count": success_count,
                        "error_count": error_count,
                        "total_symbols": total_symbols,
                        "message": f"成功同步 {success_count}/{total_symbols} 只股票的基础数据"
                    }
                    logger.info(f"✅ 批量基础数据同步完成(BaoStock): {success_count}/{total_symbols}")
                else:
                    result["basic_sync"] = {
                        "success_count": 0,
                        "error_count": total_symbols,
                        "error": f"基础数据同步仅支持 Tushare/AKShare/BaoStock 数据源，当前数据源: {data_source}"
                    }

            except Exception as e:
                logger.error(f"❌ 批量基础数据同步失败: {e}")
                result["basic_sync"] = {
                    "success_count": 0,
                    "error_count": total_symbols,
                    "error": str(e)
                }

        # ---------- 4. 汇总统计 ----------
        # 🔥 修复：每只股票只要任一类型同步成功即视为成功（不再是取三类 max）
        #    这样三类都部分成功时，能真实反映"完全成功 / 部分成功"的股票数
        per_symbol_success = _count_symbols_success(
            symbols=symbols,
            sync_historical=sync_historical,
            sync_financial=sync_financial,
            sync_basic=sync_basic,
            result=result,
        )

        result["total_success"] = per_symbol_success["total_success"]
        result["partial_success"] = per_symbol_success["partial_success"]
        result["total_failed"] = per_symbol_success["total_failed"]
        result["total_symbols"] = total_symbols

        await batch_sync_task_service.finish_task(task_id, result=result)

        logger.info(
            f"🎉 批量同步任务完成: 完全成功 {result['total_success']}/{total_symbols}, "
            f"部分成功 {result['partial_success']}, 失败 {result['total_failed']}"
        )

    except Exception as e:
        logger.error(f"❌ 批量同步任务执行失败: {e}", exc_info=True)
        await batch_sync_task_service.finish_task(task_id, error=str(e))


def _count_symbols_success(
    symbols: List[str],
    sync_historical: bool,
    sync_financial: bool,
    sync_basic: bool,
    result: Dict[str, Any],
) -> Dict[str, int]:
    """
    统计每只股票的成功情况

    规则：
    - 全部选中的类型都成功 → 完全成功 (total_success)
    - 部分类型成功 → 部分成功 (partial_success)
    - 所有类型都失败 → 失败 (total_failed)

    注意：底层服务只返回汇总计数，不返回逐股票明细，
    因此这里基于各类型的成功数量做保守估算：
    - 当某类型 success_count == 总数时，视为该类型全部成功
    - 否则无法精确区分，保守地将该类型标记为"部分成功"
    """
    total = len(symbols)
    if total == 0:
        return {"total_success": 0, "partial_success": 0, "total_failed": 0}

    # 统计各类型的成功率
    type_results = []
    if sync_historical:
        h = result.get("historical_sync") or {}
        type_results.append((h.get("success_count", 0), h.get("error_count", 0), h.get("error")))
    if sync_financial:
        f = result.get("financial_sync") or {}
        type_results.append((f.get("success_count", 0), f.get("error_count", 0), f.get("error")))
    if sync_basic:
        b = result.get("basic_sync") or {}
        type_results.append((b.get("success_count", 0), b.get("error_count", 0), b.get("error")))

    if not type_results:
        return {"total_success": 0, "partial_success": 0, "total_failed": total}

    # 某类型整体失败（有 error 字段且成功数为 0）→ 该类型全失败
    failed_types = sum(1 for s, e, err in type_results if err and s == 0)
    # 某类型完全成功
    perfect_types = sum(1 for s, e, err in type_results if s >= total and not err)

    if failed_types == len(type_results):
        # 所有类型都失败
        return {"total_success": 0, "partial_success": 0, "total_failed": total}

    if failed_types == 0 and perfect_types == len(type_results):
        # 所有类型都完全成功
        return {"total_success": total, "partial_success": 0, "total_failed": 0}

    # 混合情况：保守估算 —— 至少有 min(success_count) 只股票全部类型成功
    min_success = min(s for s, e, err in type_results)
    total_success = min(min_success, total)
    # 至少有 max(success_count) 只股票至少一个类型成功
    max_success = max(s for s, e, err in type_results)
    partial_or_success = min(max_success, total)
    partial_success = max(0, partial_or_success - total_success)
    total_failed = total - total_success - partial_success

    return {
        "total_success": total_success,
        "partial_success": partial_success,
        "total_failed": total_failed,
    }


@router.get("/task/{task_id}")
async def get_batch_sync_task(
    task_id: str,
    current_user: dict = Depends(get_current_user)
):
    """
    查询批量同步任务状态与结果

    - **task_id**: 任务ID（由 POST /api/stock-sync/batch 返回）
    """
    try:
        task = await batch_sync_task_service.get_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="任务不存在")

        return ok(
            data=task,
            message=f"任务状态: {task.get('status')}"
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"❌ 查询任务失败: {e}")
        raise HTTPException(status_code=500, detail=f"查询任务失败: {str(e)}")


@router.get("/tasks")
async def list_batch_sync_tasks(
    limit: int = 20,
    current_user: dict = Depends(get_current_user)
):
    """查询最近的批量同步任务列表"""
    try:
        tasks = await batch_sync_task_service.list_tasks(limit=limit)
        return ok(data={"tasks": tasks, "total": len(tasks)}, message=f"获取到 {len(tasks)} 个任务")
    except Exception as e:
        logger.error(f"❌ 查询任务列表失败: {e}")
        raise HTTPException(status_code=500, detail=f"查询任务列表失败: {str(e)}")


@router.get("/status/{symbol}")
async def get_sync_status(
    symbol: str,
    current_user: dict = Depends(get_current_user)
):
    """
    获取股票的同步状态
    
    返回最后同步时间、数据条数等信息
    """
    try:
        from app.core.database import get_mongo_db
        
        db = get_mongo_db()
        
        # 查询历史数据最后同步时间
        hist_doc = await db.historical_data.find_one(
            {"symbol": symbol},
            sort=[("date", -1)]
        )
        
        # 查询财务数据最后同步时间
        fin_doc = await db.stock_financial_data.find_one(
            {"symbol": symbol},
            sort=[("updated_at", -1)]
        )
        
        # 统计历史数据条数
        hist_count = await db.historical_data.count_documents({"symbol": symbol})
        
        # 统计财务数据条数
        fin_count = await db.stock_financial_data.count_documents({"symbol": symbol})
        
        return ok(data={
            "symbol": symbol,
            "historical_data": {
                "last_sync": hist_doc.get("updated_at") if hist_doc else None,
                "last_date": hist_doc.get("date") if hist_doc else None,
                "total_records": hist_count
            },
            "financial_data": {
                "last_sync": fin_doc.get("updated_at") if fin_doc else None,
                "last_report_period": fin_doc.get("report_period") if fin_doc else None,
                "total_records": fin_count
            }
        })
        
    except Exception as e:
        logger.error(f"❌ 获取同步状态失败: {e}")
        raise HTTPException(status_code=500, detail=f"获取同步状态失败: {str(e)}")

