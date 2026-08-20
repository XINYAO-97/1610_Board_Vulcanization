"""MySQL persistence for parsed board collection records.

The module deliberately does not connect at import time.  A connection is
opened only when ``save_board_records`` or ``load_active_board_records`` is
called, which keeps the rest of the application importable when persistence is
not configured yet.
"""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

try:
    from dotenv import load_dotenv
except ModuleNotFoundError:  # Environment variables still work without dotenv.
    load_dotenv = None  # type: ignore[assignment]

try:
    import pymysql
except ModuleNotFoundError:  # Keep application imports working before install.
    pymysql = None  # type: ignore[assignment]


TABLE_NAME = "t_board_collection_record"
FAULT_CODE_THRESHOLD = 0x16
DOTENV_PATH = Path(__file__).resolve().parents[2] / ".env"

if load_dotenv is not None:
    load_dotenv(dotenv_path=DOTENV_PATH, override=False)


class DatabaseError(RuntimeError):
    """Base exception for persistence configuration and operations."""


class DatabaseDependencyError(DatabaseError):
    """Raised when the optional-at-import-time MySQL driver is unavailable."""


class DatabaseConfigurationError(DatabaseError):
    """Raised when required database environment variables are invalid."""


class DatabaseConnectionError(DatabaseError):
    """Raised when a MySQL connection cannot be established."""


class DatabaseOperationError(DatabaseError):
    """Raised when saving or loading records fails."""


def _connection_config() -> Dict[str, Any]:
    required_names = ("DB_HOST", "DB_NAME", "DB_USER")
    missing = [name for name in required_names if not os.getenv(name, "").strip()]
    if "DB_PASSWORD" not in os.environ:
        missing.append("DB_PASSWORD")
    if missing:
        raise DatabaseConfigurationError(
            "数据库配置不完整，缺少环境变量: " + ", ".join(missing)
        )

    raw_port = os.getenv("DB_PORT", "3306").strip()
    try:
        port = int(raw_port)
    except ValueError as exc:
        raise DatabaseConfigurationError(
            f"数据库端口 DB_PORT 必须是整数，当前值: {raw_port!r}"
        ) from exc
    if not 1 <= port <= 65535:
        raise DatabaseConfigurationError(
            f"数据库端口 DB_PORT 必须在 1-65535 之间，当前值: {port}"
        )

    charset = os.getenv("DB_CHARSET", "utf8").strip() or "utf8"
    return {
        "host": os.environ["DB_HOST"].strip(),
        "port": port,
        "database": os.environ["DB_NAME"].strip(),
        "user": os.environ["DB_USER"].strip(),
        "password": os.environ["DB_PASSWORD"],
        "charset": charset,
    }


def _connect():
    if pymysql is None:
        raise DatabaseDependencyError(
            "缺少 MySQL 驱动 PyMySQL，请先执行: pip install -r requirements.txt"
        )

    config = _connection_config()
    try:
        return pymysql.connect(
            **config,
            cursorclass=pymysql.cursors.DictCursor,
            autocommit=False,
        )
    except Exception as exc:
        endpoint = f"{config['host']}:{config['port']}/{config['database']}"
        raise DatabaseConnectionError(f"无法连接 MySQL 数据库 {endpoint}: {exc}") from exc


def _text(value: Any) -> str:
    if value is None:
        return ""
    try:
        if value != value:  # Handles float/NumPy NaN without importing pandas.
            return ""
    except (TypeError, ValueError):
        pass
    return str(value).strip()


def _optional_int(value: Any) -> Optional[int]:
    text = _text(value)
    if not text:
        return None
    try:
        return int(text)
    except (TypeError, ValueError, OverflowError):
        return None


def _int_list(value: Any) -> List[int]:
    if value is None:
        return []
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError, json.JSONDecodeError):
            decoded = []
        value = decoded
    if not isinstance(value, (list, tuple, set)):
        return []

    result: List[int] = []
    for item in value:
        number = _optional_int(item)
        if number is not None:
            result.append(number)
    return result


def _date_string(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    match = re.search(r"(\d{4}-\d{2}-\d{2})", _text(value))
    if not match:
        return None
    try:
        return date.fromisoformat(match.group(1)).isoformat()
    except ValueError:
        return None


def _json_int_list(value: Any) -> str:
    return json.dumps(_int_list(value), ensure_ascii=False, separators=(",", ":"))


def _record_values(
    record: Mapping[str, Any],
    folder_path: str,
    user_id: str,
) -> Optional[Tuple[Any, ...]]:
    board_type = _text(record.get("单板类型"))
    board_sn = _text(record.get("条码2"))
    if not board_type or not board_sn:
        return None

    codes = _int_list(record.get("codes"))
    fault_codes = _int_list(record.get("fault_codes"))
    if not fault_codes:
        fault_codes = [code for code in codes if code < FAULT_CODE_THRESHOLD]

    collection_date = _date_string(record.get("日期"))
    if collection_date is None:
        collection_date = _date_string(record.get("采集日期"))
    year = _optional_int(record.get("年份"))
    month = _optional_int(record.get("月份"))
    if collection_date:
        year = year if year is not None else int(collection_date[:4])
        month = month if month is not None else int(collection_date[5:7])

    supplied_sum = _optional_int(record.get("code_sum"))
    code_sum = supplied_sum if supplied_sum is not None else sum(codes)
    supplied_fault = record.get("is_fault")
    if supplied_fault is None:
        is_fault = bool(fault_codes)
    elif isinstance(supplied_fault, str):
        is_fault = supplied_fault.strip().lower() in {"1", "true", "yes", "是"}
    else:
        is_fault = bool(supplied_fault)
    audit_user = _text(user_id) or "system"

    return (
        board_type,
        board_sn,
        collection_date,
        _text(record.get("省份")),
        _text(record.get("城市")),
        _text(record.get("网元名称")),
        _text(record.get("匹配值")),
        _text(record.get("版本号")),
        _text(record.get("端口值")),
        min(codes) if codes else None,
        code_sum,
        _text(record.get("文件名")),
        _text(folder_path) or _text(record.get("文件夹路径")),
        _text(record.get("文件路径")),
        _text(record.get("条码1")),
        _text(record.get("时间")),
        _text(record.get("采集日期")),
        year,
        month,
        _json_int_list(codes),
        _json_int_list(fault_codes),
        int(is_fault),
        0,
        audit_user,
        audit_user,
    )


_INSERT_SQL = f"""
INSERT INTO `{TABLE_NAME}` (
    `board_type`, `board_sn`, `collection_date`, `province`, `city`,
    `site_name`, `slot_no`, `board_version`, `port_value`, `min_code`,
    `code_sum`, `file_name`, `folder_path`, `file_path`, `barcode1`,
    `record_time`, `collection_clock`, `collection_year`, `collection_month`,
    `code_values`, `fault_code_values`, `is_fault`, `del_flag`, `creator`,
    `create_date`, `updator`
) VALUES (
    %s, %s, %s, %s, %s,
    %s, %s, %s, %s, %s,
    %s, %s, %s, %s, %s,
    %s, %s, %s, %s,
    %s, %s, %s, %s, %s,
    NOW(), %s
)
ON DUPLICATE KEY UPDATE
    `collection_date` = VALUES(`collection_date`),
    `province` = VALUES(`province`),
    `city` = VALUES(`city`),
    `site_name` = VALUES(`site_name`),
    `slot_no` = VALUES(`slot_no`),
    `board_version` = VALUES(`board_version`),
    `port_value` = VALUES(`port_value`),
    `min_code` = VALUES(`min_code`),
    `code_sum` = VALUES(`code_sum`),
    `file_name` = VALUES(`file_name`),
    `folder_path` = VALUES(`folder_path`),
    `file_path` = VALUES(`file_path`),
    `barcode1` = VALUES(`barcode1`),
    `record_time` = VALUES(`record_time`),
    `collection_clock` = VALUES(`collection_clock`),
    `collection_year` = VALUES(`collection_year`),
    `collection_month` = VALUES(`collection_month`),
    `code_values` = VALUES(`code_values`),
    `fault_code_values` = VALUES(`fault_code_values`),
    `is_fault` = VALUES(`is_fault`),
    `del_flag` = '0',
    `updator` = VALUES(`updator`)
"""


def save_board_records(
    records: Iterable[Mapping[str, Any]],
    folder_path: str,
    user_id: str = "system",
) -> int:
    """Insert or replace parsed boards by ``board_type + board_sn``.

    Records without either primary-key component are skipped.  The returned
    number is the number of valid input records submitted successfully, not
    MySQL's affected-row count (which reports an update as two affected rows).
    """

    rows = []
    for record in records:
        values = _record_values(record, folder_path, user_id)
        if values is not None:
            rows.append(values)
    if not rows:
        return 0

    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.executemany(_INSERT_SQL, rows)
        connection.commit()
    except Exception as exc:
        try:
            connection.rollback()
        except Exception:
            pass
        raise DatabaseOperationError(f"保存单板解析结果失败: {exc}") from exc
    finally:
        connection.close()
    return len(rows)


_SELECT_SQL = f"""
SELECT
    `board_type`, `board_sn`, `collection_date`, `province`, `city`,
    `site_name`, `slot_no`, `board_version`, `port_value`, `min_code`,
    `code_sum`, `file_name`, `folder_path`, `file_path`, `barcode1`,
    `record_time`, `collection_clock`, `collection_year`, `collection_month`,
    `code_values`, `fault_code_values`, `is_fault`
FROM `{TABLE_NAME}`
WHERE `del_flag` = 0
ORDER BY `update_date` DESC, `collection_date` DESC, `board_type`, `board_sn`
"""


def _loaded_record(row: Mapping[str, Any]) -> Dict[str, Any]:
    codes = _int_list(row.get("code_values"))
    fault_codes = _int_list(row.get("fault_code_values"))
    collection_date = _date_string(row.get("collection_date")) or ""
    year = _optional_int(row.get("collection_year"))
    month = _optional_int(row.get("collection_month"))
    if collection_date:
        year = year if year is not None else int(collection_date[:4])
        month = month if month is not None else int(collection_date[5:7])

    code_sum = _optional_int(row.get("code_sum"))
    is_fault = _optional_int(row.get("is_fault"))
    return {
        "文件名": _text(row.get("file_name")),
        "网元名称": _text(row.get("site_name")),
        "文件夹路径": _text(row.get("folder_path")),
        "文件路径": _text(row.get("file_path")),
        "匹配值": _text(row.get("slot_no")),
        "单板类型": _text(row.get("board_type")),
        "省份": _text(row.get("province")),
        "城市": _text(row.get("city")),
        "条码1": _text(row.get("barcode1")),
        "条码2": _text(row.get("board_sn")),
        "版本号": _text(row.get("board_version")),
        "端口值": _text(row.get("port_value")),
        "时间": _text(row.get("record_time")),
        "采集日期": _text(row.get("collection_clock")),
        "日期": collection_date,
        "年份": year,
        "月份": month,
        "codes": codes,
        "fault_codes": fault_codes,
        "is_fault": bool(is_fault),
        "code_sum": code_sum if code_sum is not None else sum(codes),
    }


def load_active_board_records() -> List[Dict[str, Any]]:
    """Load all non-deleted rows in DataProcessor's board-record shape."""

    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute(_SELECT_SQL)
            rows = cursor.fetchall()
    except Exception as exc:
        raise DatabaseOperationError(f"读取已保存的单板解析结果失败: {exc}") from exc
    finally:
        connection.close()
    return [_loaded_record(row) for row in rows]
