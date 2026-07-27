import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from fastapi import HTTPException

import data_processor as data_processor_module
from api.routes import analyze as analyze_routes
from api.services import analytics
from data_processor import DataProcessor


EXPORT_COLUMNS = [
    "采集日期",
    "省份",
    "城市",
    "网元名称",
    "单板类型",
    "槽位号",
    "单板SN",
    "版本号",
    "端口值",
    "最小code值",
    "code合数",
]


class DataProcessorExportFieldsTest(unittest.TestCase):
    def setUp(self):
        self.processor = DataProcessor()

    def _extract(self, content: str):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.txt"
            path.write_text(content, encoding="utf-8")
            extracted = self.processor.extract_pattern_from_file(path)
        return next(iter(extracted.values()))

    def test_r23_extracts_base_model_and_keeps_formatted_hex_ports(self):
        ds_values = ",".join(["0x1111"] * 26 + ["0x27"])
        rows = self._extract(
            "\n".join([
                "display device",
                "78 XXD1SCACYY",
                "</Message>",
                "display elabel brief",
                "MPU78 LABEL SN-R23 EXTRA",
                "</Message>",
                "display board-reset",
                "Board 78 reset information:",
                "-- 1. DATE:2025-06-20",
                "</Message>",
                " 78 module cpu_serdes_info",
                "macro3,ds3",
                "line one",
                "line two",
                f"DS_TX:{ds_values},",
                "</Message>",
                "display startup",
                "software R23",
                "</Message>",
            ])
        )

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["number"], "78")
        self.assertEqual(rows[0]["board_type"], "D1SCAC")
        self.assertEqual(rows[0]["match_version"], ["R23"])
        self.assertEqual(
            self.processor._format_fourth_match(rows[0]["fourth_match"]),
            "macro3 lane3 0x27",
        )

    def test_r024_keeps_all_macro_lane_values_in_one_string(self):
        rows = self._extract(
            "\n".join([
                "display device",
                "78 D1SCAC",
                "</Message>",
                "display elabel brief",
                "MPU78 LABEL SN-R024 EXTRA",
                "</Message>",
                "display clock | no-more",
                "2026-02-10",
                "</Message>",
                "serdes slot 78 ",
                "macro 0 lane 0: code-up:0x27",
                "macro 1 lane 1: code-up:0x3F",
                "macro 3 lane 0: code-up:0x3F",
                "</Message>",
                "display startup",
                "software R024",
                "</Message>",
            ])
        )

        self.assertEqual(rows[0]["board_type"], "D1SCAC")
        self.assertEqual(rows[0]["match_version"], ["R024"])
        self.assertEqual(
            " ".join(rows[0]["fifth_match"]),
            "macro 0 lane 0 0x27 | macro 1 lane 1 0x3F | macro 3 lane 0 0x3F",
        )

    def test_board_record_uses_web_date_and_sums_every_port_code(self):
        frame = pd.DataFrame([
            {
                "文件路径": "2026年巡检/上海/上海20260311/工程师报告/site-a.txt",
                "文件名": "site-a.txt",
                "匹配值": "78",
                "单板类型": "D1SCAC",
                "省份": "上海市",
                "城市": "上海市",
                "条码1": "LABEL",
                "条码2": "SN-1",
                "版本号": "R024",
                "code": "macro 0 lane 0 0x27 | macro 1 lane 1 0x3F",
                "时间": "2025-02-10",
                "采集日期": "2025-02-10",
            },
            {
                "文件路径": "2026年巡检/上海/上海20260311/工程师报告/site-a.TXT",
                "文件名": "site-a.TXT",
                "匹配值": "78",
                "单板类型": "D1SCAC",
                "省份": "上海市",
                "城市": "上海市",
                "条码1": "LABEL",
                "条码2": "SN-1",
                "版本号": "R024",
                "code": "macro 1 lane 1 0x3F | macro 3 lane 0 0x3F",
                "时间": "2025-02-10",
                "采集日期": "2025-02-10",
            },
        ])

        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch.object(data_processor_module, "AGENT_DEBUG_LOG_PATH", str(Path(tmp) / "debug.log")),
                patch.object(data_processor_module, "DEBUG_SESSION_LOG_PATH", str(Path(tmp) / "session.log")),
            ):
                records = self.processor.build_board_records(frame)

        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record["日期"], "2026-03-11")
        self.assertEqual(record["年份"], 2026)
        self.assertEqual(record["月份"], 3)
        self.assertEqual(
            record["端口值"],
            "macro 0 lane 0 0x27 | macro 1 lane 1 0x3F | macro 3 lane 0 0x3F",
        )
        self.assertEqual(record["codes"], [0x27, 0x3F, 0x3F])
        self.assertEqual(record["code_sum"], 165)
        trend = self.processor.get_code_sum_trend(records, chips=["SN-1"])
        self.assertEqual(trend[0]["points"][0]["code_sum"], 165)


class FilteredExcelExportTest(unittest.TestCase):
    def setUp(self):
        self.records = [
            {
                "日期": "2026-03-11",
                "省份": "广东省",
                "城市": "广州市",
                "网元名称": "网元A",
                "单板类型": "D1SCAC",
                "匹配值": "78",
                "条码2": "SN-A",
                "版本号": "R024",
                "端口值": "macro 0 lane 0 0x27 | macro 1 lane 1 0x3F | macro 3 lane 0 0x3F",
                "codes": [0x27, 0x3F, 0x3F],
                "code_sum": 165,
                "年份": 2026,
                "月份": 3,
            },
            {
                "日期": "2025-02-10",
                "省份": "上海市",
                "城市": "上海市",
                "网元名称": "网元B",
                "单板类型": "D1SCAB",
                "匹配值": "51",
                "条码2": "SN-B",
                "版本号": "R23",
                "端口值": "",
                "codes": [],
                "code_sum": 0,
                "年份": 2025,
                "月份": 2,
            },
        ]

    def _export(self, output_dir: str, **filters) -> pd.DataFrame:
        with (
            patch.object(analytics, "_board_records", self.records),
            patch.object(analytics.tempfile, "gettempdir", return_value=output_dir),
        ):
            output_path = analytics.export_excel(**filters)
        return pd.read_excel(output_path, dtype={"槽位号": str, "单板SN": str})

    def test_export_has_exact_columns_and_preserves_one_cell_hex_ports(self):
        with tempfile.TemporaryDirectory() as tmp:
            frame = self._export(
                tmp,
                chip="SN-A",
                province="广东省",
                city="广州市",
                site="网元A",
                years="2026",
                months="3",
            )

        self.assertEqual(list(frame.columns), EXPORT_COLUMNS)
        self.assertEqual(len(frame), 1)
        self.assertEqual(frame.loc[0, "单板类型"], "D1SCAC")
        self.assertEqual(frame.loc[0, "槽位号"], "78")
        self.assertEqual(
            frame.loc[0, "端口值"],
            "macro 0 lane 0 0x27 | macro 1 lane 1 0x3F | macro 3 lane 0 0x3F",
        )
        self.assertEqual(frame.loc[0, "最小code值"], "0x27 | 39")
        self.assertEqual(frame.loc[0, "code合数"], 165)

    def test_each_filter_is_optional_and_uses_existing_or_and_semantics(self):
        cases = [
            ({}, 2),
            ({"chip": "SN-A"}, 1),
            ({"province": "广东省"}, 1),
            ({"city": "广州市"}, 1),
            ({"site": "网元A"}, 1),
            ({"years": "2026"}, 1),
            ({"months": "3"}, 1),
            ({"chip": "SN-A,SN-B"}, 2),
            ({"chip": "SN-A", "province": "上海市"}, 0),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for filters, expected_count in cases:
                with self.subTest(filters=filters):
                    frame = self._export(tmp, **filters)
                    self.assertEqual(len(frame), expected_count)

    def test_min_code_is_uppercase_hex_with_at_least_two_digits(self):
        self.records[0] = {
            **self.records[0],
            "端口值": "macro 0 lane 0 0x5 | macro 1 lane 1 0x3F",
            "codes": [0x05, 0x3F],
            "code_sum": 68,
        }
        with tempfile.TemporaryDirectory() as tmp:
            frame = self._export(tmp, chip="SN-A")

        self.assertEqual(frame.loc[0, "最小code值"], "0x05 | 5")
        self.assertEqual(frame.loc[0, "code合数"], 68)

    def test_zero_matches_exports_headers_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            frame = self._export(tmp, chip="missing")

        self.assertTrue(frame.empty)
        self.assertEqual(list(frame.columns), EXPORT_COLUMNS)

    def test_export_without_analysis_keeps_existing_error(self):
        with patch.object(analytics, "_board_records", []):
            with self.assertRaisesRegex(ValueError, "请先执行分析"):
                analytics.export_excel()


class ExportRouteTest(unittest.TestCase):
    def test_route_forwards_all_optional_filters(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "filtered.xlsx"
            output.write_bytes(b"xlsx")
            with patch.object(analytics, "export_excel", return_value=str(output)) as export_mock:
                response = analyze_routes.export_excel(
                    chip="SN-A,SN-B",
                    province="广东省",
                    city="广州市",
                    site="网元A",
                    years="2025,2026",
                    months="2,3",
                )

        export_mock.assert_called_once_with(
            chip="SN-A,SN-B",
            province="广东省",
            city="广州市",
            site="网元A",
            years="2025,2026",
            months="2,3",
        )
        self.assertEqual(
            response.media_type,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    def test_route_converts_missing_analysis_error_to_http_400(self):
        with patch.object(analytics, "export_excel", side_effect=ValueError("请先执行分析")):
            with self.assertRaises(HTTPException) as raised:
                analyze_routes.export_excel()

        self.assertEqual(raised.exception.status_code, 400)
        self.assertEqual(raised.exception.detail, "请先执行分析")


if __name__ == "__main__":
    unittest.main()
