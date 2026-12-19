"""
中国市场数据提供器
包含 A股、港股等中国市场的数据源
"""

# 导入 AKShare 提供器
try:
    from .akshare import AKShareProvider
    AKSHARE_AVAILABLE = True
except ImportError:
    AKShareProvider = None
    AKSHARE_AVAILABLE = False

# 导入 Tushare 提供器
try:
    from .tushare import TushareProvider
    TUSHARE_AVAILABLE = True
except ImportError:
    TushareProvider = None
    TUSHARE_AVAILABLE = False

# 导入 Baostock 提供器
try:
    from .baostock import BaostockProvider
    BAOSTOCK_AVAILABLE = True
except ImportError:
    BaostockProvider = None
    BAOSTOCK_AVAILABLE = False

# 导入 a-stock-data 提供器（16层/106端点，零鉴权）
try:
    from .astock_data import (
        AStockDataProvider,
        get_astock_data_provider,
        list_endpoints as list_astock_endpoints,
        call_endpoint as call_astock_endpoint,
    )
    ASTOCK_DATA_AVAILABLE = True
except ImportError:
    AStockDataProvider = None
    get_astock_data_provider = None
    list_astock_endpoints = None
    call_astock_endpoint = None
    ASTOCK_DATA_AVAILABLE = False

# 导入基本面快照工具
try:
    from .fundamentals_snapshot import get_fundamentals_snapshot
    FUNDAMENTALS_SNAPSHOT_AVAILABLE = True
except ImportError:
    get_fundamentals_snapshot = None
    FUNDAMENTALS_SNAPSHOT_AVAILABLE = False

__all__ = [
    'AKShareProvider',
    'AKSHARE_AVAILABLE',
    'TushareProvider',
    'TUSHARE_AVAILABLE',
    'BaostockProvider',
    'BAOSTOCK_AVAILABLE',
    'AStockDataProvider',
    'get_astock_data_provider',
    'list_astock_endpoints',
    'call_astock_endpoint',
    'ASTOCK_DATA_AVAILABLE',
    'get_fundamentals_snapshot',
    'FUNDAMENTALS_SNAPSHOT_AVAILABLE',
]

