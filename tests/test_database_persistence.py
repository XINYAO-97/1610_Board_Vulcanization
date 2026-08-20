import tempfile
import unittest
from datetime import date
from unittest.mock import MagicMock, patch

import pandas as pd
from fastapi import HTTPException

from api.schemas import AnalyzeRequest
from api.routes import analyze as analyze_routes
from api.services import analytics, database


def _mock_connection(rows=None):
    connection = MagicMock()
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = list(rows or [])
    return connection, cursor


def _saved_board_record(**overrides):
    record = {
        "文件名": "site-a.txt",
        "网元名称": "网元A",
        "文件夹路径": "/saved/folder",
        "文件路径": "2026/广东/site-a.txt",
        "匹配值": "78",
        "单板类型": "D1SCAC",
        "省份": "广东省",
        "城市": "广州市",
        "条码1": "LABEL-1",
        "条码2": "SN-001",
        "版本号": "R024",
        "端口值": "macro 0 lane 0 0x16 | macro 1 lane 1 0x10 | macro 2 lane 0 0x16",
        "时间": "2026-03-11 09:10:11",
        "采集日期": "2026-03-11",
        "日期": "2026-03-11",
        "年份": 2026,
        "月份": 3,
        "codes": [0x16, 0x10, 0x16],
        "fault_codes": [0x10],
        "is_fault": True,
        "code_sum": 60,
    }
    record.update(overrides)
    return record


class DatabaseRepositoryTest(unittest.TestCase):
    def test_save_maps_records_and_uses_composite_key_upsert(self):
        connection, cursor = _mock_connection()
        first = _saved_board_record()
        updated = _saved_board_record(
            **{
                "城市": "深圳市",
                "端口值": "macro 0 lane 0 0x20",
                "codes": [0x20],
                "fault_codes": [],
                "is_fault": False,
                "code_sum": 32,
            }
        )

        with patch.object(database, "_connect", return_value=connection):
            saved_count = database.save_board_records(
                [first, updated, {"单板类型": "D1SCAC", "条码2": ""}],
                "/analysis/input",
                user_id="system",
            )

        self.assertEqual(saved_count, 2)
        sql, rows = cursor.executemany.call_args.args
        self.assertIn("ON DUPLICATE KEY UPDATE", sql)
        self.assertIn("`del_flag` = '0'", sql)
        self.assertIn("`updator` = VALUES(`updator`)", sql)
        self.assertEqual(len(rows), 2)

        first_values = rows[0]
        self.assertEqual(first_values[0:3], ("D1SCAC", "SN-001", "2026-03-11"))
        self.assertEqual(first_values[3:11], (
            "广东省",
            "广州市",
            "网元A",
            "78",
            "R024",
            first["端口值"],
            0x10,
            60,
        ))
        self.assertEqual(first_values[12], "/analysis/input")
        self.assertEqual(first_values[17:22], (2026, 3, "[22,16,22]", "[16]", 1))
        self.assertEqual(first_values[22:25], (0, "system", "system"))

        updated_values = rows[1]
        self.assertEqual(updated_values[0:2], first_values[0:2])
        self.assertEqual(updated_values[4], "深圳市")
        self.assertEqual(updated_values[9:11], (0x20, 32))
        self.assertEqual(updated_values[19:22], ("[32]", "[]", 0))
        connection.commit.assert_called_once_with()
        connection.rollback.assert_not_called()
        connection.close.assert_called_once_with()

    def test_load_restores_database_rows_to_board_record_shape(self):
        row = {
            "board_type": "D1SCAC",
            "board_sn": "SN-001",
            "collection_date": date(2026, 3, 11),
            "province": "广东省",
            "city": "广州市",
            "site_name": "网元A",
            "slot_no": "78",
            "board_version": "R024",
            "port_value": "macro 0 lane 0 0x16 | macro 1 lane 1 0x10",
            "code_sum": 38,
            "file_name": "site-a.txt",
            "folder_path": "/saved/folder",
            "file_path": "2026/广东/site-a.txt",
            "barcode1": "LABEL-1",
            "record_time": "2026-03-11 09:10:11",
            "collection_clock": "2026-03-11",
            "collection_year": None,
            "collection_month": None,
            "code_values": "[22,16]",
            "fault_code_values": "[16]",
            "is_fault": 1,
        }
        connection, cursor = _mock_connection([row])

        with patch.object(database, "_connect", return_value=connection):
            records = database.load_active_board_records()

        cursor.execute.assert_called_once_with(database._SELECT_SQL)
        self.assertIn("WHERE `del_flag` = 0", cursor.execute.call_args.args[0])
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record["单板类型"], "D1SCAC")
        self.assertEqual(record["条码2"], "SN-001")
        self.assertEqual(record["文件夹路径"], "/saved/folder")
        self.assertEqual(record["日期"], "2026-03-11")
        self.assertEqual((record["年份"], record["月份"]), (2026, 3))
        self.assertEqual(record["codes"], [22, 16])
        self.assertEqual(record["fault_codes"], [16])
        self.assertTrue(record["is_fault"])
        self.assertEqual(record["code_sum"], 38)
        connection.close.assert_called_once_with()


class AnalyticsRestoreStateTest(unittest.TestCase):
    def test_restore_empty_database_returns_empty_state(self):
        with (
            patch.object(database, "load_active_board_records", return_value=[]),
            patch.object(analytics, "_board_records", [_saved_board_record()]),
            patch.object(analytics, "_current_df", object()),
            patch.object(analytics, "_last_folder", "/old/folder"),
        ):
            state = analytics.restore_saved_state()

            self.assertFalse(state["has_data"])
            self.assertEqual(state["total_boards"], 0)
            self.assertEqual(state["folder_path"], "")
            self.assertEqual(state["filters"]["chips"], [])
            self.assertEqual(state["filters"]["folder_path"], "")
            self.assertEqual(analytics._board_records, [])
            self.assertIsNone(analytics._current_df)
            self.assertEqual(analytics._last_folder, analytics.DEFAULT_FOLDER)

    def test_restore_nonempty_database_rebuilds_filters_and_memory(self):
        records = [
            _saved_board_record(),
            _saved_board_record(
                **{
                    "单板类型": "F1CXPC",
                    "条码2": "SN-002",
                    "省份": "上海市",
                    "城市": "上海市",
                    "网元名称": "网元B",
                    "日期": "2025-02-10",
                    "年份": 2025,
                    "月份": 2,
                }
            ),
        ]
        with (
            patch.object(database, "load_active_board_records", return_value=records),
            patch.object(analytics, "_board_records", []),
            patch.object(analytics, "_current_df", object()),
            patch.object(analytics, "_last_folder", analytics.DEFAULT_FOLDER),
        ):
            state = analytics.restore_saved_state()

            self.assertTrue(state["has_data"])
            self.assertEqual(state["total_boards"], 2)
            self.assertEqual(state["folder_path"], "/saved/folder")
            self.assertEqual(state["filters"]["chips"], ["SN-001", "SN-002"])
            self.assertEqual(state["filters"]["provinces"], ["上海市", "广东省"])
            self.assertEqual(state["filters"]["years"], [2025, 2026])
            self.assertEqual(state["filters"]["year_month_map"], {2025: [2], 2026: [3]})
            self.assertEqual(analytics._board_records, records)
            self.assertIsNone(analytics._current_df)

    def test_restore_database_failure_raises_clear_persistence_error(self):
        failure = database.DatabaseConnectionError("连接被拒绝")
        with (
            patch.object(database, "load_active_board_records", side_effect=failure),
            patch.object(analytics, "_board_records", ["existing"]),
        ):
            with self.assertRaisesRegex(
                analytics.PersistenceError,
                "从数据库恢复已保存数据失败: 连接被拒绝",
            ):
                analytics.restore_saved_state()
            self.assertEqual(analytics._board_records, ["existing"])


class AnalyticsAnalyzePersistenceTest(unittest.TestCase):
    def test_analyze_saves_then_immediately_loads_all_active_history(self):
        current = _saved_board_record(**{"条码2": "SN-CURRENT"})
        historical = _saved_board_record(
            **{
                "单板类型": "F1CXPC",
                "条码2": "SN-HISTORY",
                "日期": "2025-02-10",
                "年份": 2025,
                "月份": 2,
            }
        )
        frame = pd.DataFrame([{"parsed": True}])

        with tempfile.TemporaryDirectory() as folder:
            with (
                patch.object(analytics._processor, "analyze_folder", return_value=frame),
                patch.object(analytics._processor, "build_board_records", return_value=[current]),
                patch.object(database, "save_board_records", return_value=1) as save_mock,
                patch.object(
                    database,
                    "load_active_board_records",
                    return_value=[historical, current],
                ) as load_mock,
                patch.object(analytics, "_board_records", []),
                patch.object(analytics, "_current_df", None),
                patch.object(analytics, "_last_folder", analytics.DEFAULT_FOLDER),
            ):
                result = analytics.analyze_folder(folder)

                save_mock.assert_called_once_with([current], folder, user_id="system")
                load_mock.assert_called_once_with()
                self.assertEqual(analytics._board_records, [historical, current])
                self.assertEqual(result["total_boards"], 2)
                self.assertEqual(
                    result["filters"]["chips"],
                    ["SN-CURRENT", "SN-HISTORY"],
                )

    def test_analyze_route_returns_503_when_persistence_fails(self):
        with patch.object(
            analytics,
            "analyze_folder",
            side_effect=analytics.PersistenceError("数据库不可用"),
        ):
            with self.assertRaises(HTTPException) as raised:
                analyze_routes.analyze(AnalyzeRequest(folder_path="/input"))

        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(raised.exception.detail, "数据库不可用")


class SavedStateRouteTest(unittest.TestCase):
    def test_state_endpoint_returns_typed_state_response(self):
        restored = {
            "has_data": True,
            "total_boards": 1,
            "folder_path": "/saved/folder",
            "filters": {
                "chips": ["SN-001"],
                "provinces": ["广东省"],
                "city_map": {"广东省": ["广州市"]},
                "standalone_cities": [],
                "years": [2026],
                "year_month_map": {2026: [3]},
                "site_names": ["网元A"],
                "latest_year": 2026,
                "latest_month": 3,
                "folder_path": "/saved/folder",
            },
        }
        with patch.object(analytics, "restore_saved_state", return_value=restored):
            response = analyze_routes.saved_state()

        self.assertTrue(response.has_data)
        self.assertEqual(response.total_boards, 1)
        self.assertEqual(response.folder_path, "/saved/folder")
        self.assertEqual(response.filters.chips, ["SN-001"])
        self.assertEqual(response.filters.year_month_map, {2026: [3]})

    def test_state_endpoint_returns_503_for_database_failure(self):
        with patch.object(
            analytics,
            "restore_saved_state",
            side_effect=analytics.PersistenceError("从数据库恢复已保存数据失败: 连接超时"),
        ):
            with self.assertRaises(HTTPException) as raised:
                analyze_routes.saved_state()

        self.assertEqual(raised.exception.status_code, 503)
        self.assertIn("连接超时", raised.exception.detail)


if __name__ == "__main__":
    unittest.main()
