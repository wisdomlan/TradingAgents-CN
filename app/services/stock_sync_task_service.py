"""
股票批量同步任务服务

为批量股票数据同步提供异步任务 + 进度跟踪能力：
- 创建任务并立即返回 task_id（避免 HTTP 请求长时间阻塞导致超时）
- 后台执行同步任务，实时更新进度
- 通过 task_id 轮询查询任务状态与结果

任务状态持久化在 MongoDB `stock_sync_tasks` 集合，
便于服务重启后仍可查询历史任务。
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger("webapi")

TASK_COLLECTION = "stock_sync_tasks"

# 任务状态
STATUS_PENDING = "pending"
STATUS_RUNNING = "running"
STATUS_SUCCESS = "success"
STATUS_FAILED = "failed"


def _now_iso() -> str:
    """当前时间 ISO 字符串"""
    return datetime.now(timezone.utc).isoformat()


class BatchSyncTaskService:
    """批量同步任务服务（单例）"""

    def __init__(self) -> None:
        self._db = None
        self._indexes_ensured = False

    # ------------------------------------------------------------------
    # 内部工具
    # ------------------------------------------------------------------
    async def _get_db(self):
        """获取数据库实例（延迟导入，避免模块级循环依赖）"""
        if self._db is None:
            from app.core.database import get_mongo_db
            self._db = get_mongo_db()
        return self._db

    async def _ensure_indexes(self) -> None:
        """确保索引存在"""
        if self._indexes_ensured:
            return
        try:
            db = await self._get_db()
            coll = db[TASK_COLLECTION]
            await coll.create_index("task_id", unique=True, name="task_id_unique", background=True)
            await coll.create_index("status", name="status_index", background=True)
            await coll.create_index("created_at", name="created_at_index", background=True)
            self._indexes_ensured = True
            logger.info("✅ 批量同步任务索引检查完成")
        except Exception as e:
            logger.warning(f"⚠️ 创建批量同步任务索引失败（忽略）: {e}")

    # ------------------------------------------------------------------
    # 任务生命周期
    # ------------------------------------------------------------------
    async def create_task(self, request: Dict[str, Any]) -> str:
        """创建任务，返回 task_id"""
        await self._ensure_indexes()
        db = await self._get_db()

        task_id = f"batch_sync_{uuid.uuid4().hex[:12]}"
        now = _now_iso()

        doc = {
            "task_id": task_id,
            "status": STATUS_PENDING,
            "progress": 0,
            "message": "任务已创建，等待执行",
            "created_at": now,
            "updated_at": now,
            "started_at": None,
            "finished_at": None,
            "request": request,
            "result": None,
            "error": None,
        }

        await db[TASK_COLLECTION].insert_one(doc)
        logger.info(f"📋 创建批量同步任务: {task_id} ({len(request.get('symbols', []))} 只股票)")
        return task_id

    async def update_progress(
        self,
        task_id: str,
        progress: int,
        message: str,
        status: Optional[str] = None,
    ) -> None:
        """更新任务进度"""
        try:
            db = await self._get_db()
            update: Dict[str, Any] = {
                "progress": max(0, min(100, int(progress))),
                "message": message,
                "updated_at": _now_iso(),
            }
            if status:
                update["status"] = status
                if status == STATUS_RUNNING:
                    update["started_at"] = _now_iso()
                elif status in (STATUS_SUCCESS, STATUS_FAILED):
                    update["finished_at"] = _now_iso()

            await db[TASK_COLLECTION].update_one(
                {"task_id": task_id}, {"$set": update}
            )
        except Exception as e:
            logger.warning(f"⚠️ 更新任务进度失败 ({task_id}): {e}")

    async def finish_task(
        self,
        task_id: str,
        result: Optional[Dict[str, Any]] = None,
        error: Optional[str] = None,
    ) -> None:
        """完成任务"""
        try:
            db = await self._get_db()
            status = STATUS_FAILED if error else STATUS_SUCCESS
            await db[TASK_COLLECTION].update_one(
                {"task_id": task_id},
                {
                    "$set": {
                        "status": status,
                        "progress": 100 if not error else None,
                        "message": "任务完成" if not error else f"任务失败: {error}",
                        "result": result,
                        "error": error,
                        "finished_at": _now_iso(),
                        "updated_at": _now_iso(),
                    }
                },
            )
            logger.info(f"✅ 批量同步任务结束: {task_id} (status={status})")
        except Exception as e:
            logger.warning(f"⚠️ 结束任务失败 ({task_id}): {e}")

    async def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        """查询任务状态"""
        try:
            db = await self._get_db()
            doc = await db[TASK_COLLECTION].find_one({"task_id": task_id})
            if not doc:
                return None
            doc.pop("_id", None)
            return doc
        except Exception as e:
            logger.error(f"❌ 查询任务失败 ({task_id}): {e}")
            return None

    async def list_tasks(self, limit: int = 20) -> List[Dict[str, Any]]:
        """查询最近的任务列表"""
        try:
            db = await self._get_db()
            cursor = db[TASK_COLLECTION].find({}).sort("created_at", -1).limit(limit)
            tasks = []
            async for doc in cursor:
                doc.pop("_id", None)
                tasks.append(doc)
            return tasks
        except Exception as e:
            logger.error(f"❌ 查询任务列表失败: {e}")
            return []


# 全局单例
batch_sync_task_service = BatchSyncTaskService()
