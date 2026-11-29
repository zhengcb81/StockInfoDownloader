"""Unit tests for parallel download functionality."""
import json
import tempfile
from unittest.mock import MagicMock, patch

import pytest

from src.stockinfo_dl.cli.batch_cli import UnifiedRunner
from src.stockinfo_dl.domain.models import DownloadResult


class TestParallelDownload:
    """Test parallel/sequential download modes."""

    def _make_config(self):
        f = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False, encoding="utf-8"
        )
        json.dump(
            {"000001": {"orgId": "9900000001", "name": "平安银行"}}, f
        )
        f.close()
        return {
            "save_dir": tempfile.mkdtemp(),
            "headless": True,
            "max_retries": 1,
            "pages": [
                {"name": "Research", "suffix": "research", "max_pages": 1}
            ],
        }

    @pytest.fixture(autouse=True)
    def _offline_names(self, monkeypatch):
        monkeypatch.setattr("main.get_real_stock_name", lambda stock_code: f"Fixture {stock_code}")

    def test_run_multi_empty_companies(self):
        """Test that empty companies list doesn't crash."""
        runner = UnifiedRunner(self._make_config())
        runner.run_multi([])  # Should not raise

    def test_run_multi_sequential_calls_run_single(self):
        """Test sequential mode calls run_single for each company."""
        config = self._make_config()
        runner = UnifiedRunner(config)
        runner.run_single = MagicMock(return_value=True)

        companies = [
            {"stock_code": "000001", "company_name": "平安银行"},
            {"stock_code": "600036", "company_name": "招商银行"},
        ]

        with patch("src.stockinfo_dl.cli.batch_cli.time.sleep"), patch("src.stockinfo_dl.cli.batch_cli.get_real_stock_name") as resolve_name:
            runner.run_multi(companies, parallel=False)

        resolve_name.assert_not_called()
        assert runner.run_single.call_count == 2
        runner.run_single.assert_any_call("000001", "平安银行")
        runner.run_single.assert_any_call("600036", "招商银行")

    def test_run_multi_parallel_uses_thread_pool(self):
        """Test parallel mode uses ThreadPoolExecutor."""
        config = self._make_config()
        runner = UnifiedRunner(config)
        runner.run_single = MagicMock(return_value=True)

        companies = [
            {"stock_code": "000001"},
            {"stock_code": "600036"},
            {"stock_code": "002415"},
        ]

        runner.run_multi(companies, parallel=True, workers=2)

        assert runner.run_single.call_count == 3

    def test_run_multi_single_company_no_parallel(self):
        """Test single company uses sequential even with parallel=True."""
        config = self._make_config()
        runner = UnifiedRunner(config)
        runner.run_single = MagicMock(return_value=True)

        companies = [{"stock_code": "000001"}]

        runner.run_multi(companies, parallel=True, workers=3)

        # Single company should call run_single once
        assert runner.run_single.call_count == 1

    def test_run_multi_handles_exceptions(self):
        """Test that one company failing doesn't stop others."""
        config = self._make_config()
        runner = UnifiedRunner(config)
        runner.run_single = MagicMock(
            side_effect=[True, Exception("Network error"), True]
        )

        companies = [
            {"stock_code": "000001"},
            {"stock_code": "600036"},
            {"stock_code": "002415"},
        ]

        # Should not raise despite the exception
        runner.run_multi(companies, parallel=True, workers=3)
        assert runner.run_single.call_count == 3

    def test_run_test_cases_empty(self):
        """Test empty test_cases list."""
        runner = UnifiedRunner(self._make_config())
        result = runner.run_test_cases([])
        assert result is True

    def test_run_test_cases_calls_download(self):
        """Test run_test_cases creates downloader for each case."""
        config = self._make_config()
        runner = UnifiedRunner(config)

        with patch("src.stockinfo_dl.cli.batch_cli.StockDownloader") as MockDownloader:
            mock_instance = MagicMock()
            mock_result = DownloadResult(success=True, downloaded_files=["file.pdf"])
            mock_instance.download.return_value = mock_result
            mock_instance.cleanup = MagicMock()
            MockDownloader.return_value = mock_instance

            result = runner.run_test_cases([
                {"stock_code": "000001", "suffix": "research"}
            ])

            assert result is True
            mock_instance.download.assert_called_once()
            mock_instance.cleanup.assert_called_once()

    def test_run_single_passes_save_subdir(self):
        """Test run_single passes save_subdir from page config to DownloadRequest."""
        config = self._make_config()
        config["pages"] = [
            {
                "name": "招股说明书",
                "suffix": "latestAnnouncement",
                "save_subdir": "raw/prospectus",
                "max_pages": 2,
            }
        ]
        runner = UnifiedRunner(config)

        with patch("src.stockinfo_dl.cli.batch_cli.StockDownloader") as MockDownloader:
            mock_instance = MagicMock()
            mock_result = DownloadResult(success=True, downloaded_files=[])
            mock_instance.download.return_value = mock_result
            mock_instance.cleanup = MagicMock()
            MockDownloader.return_value = mock_instance

            runner.run_single("300470", company_name="百傲化学")

            call_args = mock_instance.download.call_args
            request = call_args[0][0]
            assert request.save_subdir == "raw/prospectus"

    def test_run_single_without_save_subdir(self):
        """Test run_single works when page config has no save_subdir."""
        config = self._make_config()
        config["pages"] = [
            {"name": "Research", "suffix": "research", "max_pages": 1}
        ]
        runner = UnifiedRunner(config)

        with patch("src.stockinfo_dl.cli.batch_cli.StockDownloader") as MockDownloader:
            mock_instance = MagicMock()
            mock_result = DownloadResult(success=True, downloaded_files=[])
            mock_instance.download.return_value = mock_result
            mock_instance.cleanup = MagicMock()
            MockDownloader.return_value = mock_instance

            runner.run_single("300470", company_name="百傲化学")

            call_args = mock_instance.download.call_args
            request = call_args[0][0]
            assert request.save_subdir is None

    def test_run_test_cases_passes_save_subdir(self):
        """Test run_test_cases passes save_subdir from test case config."""
        config = self._make_config()
        runner = UnifiedRunner(config)

        with patch("src.stockinfo_dl.cli.batch_cli.StockDownloader") as MockDownloader:
            mock_instance = MagicMock()
            mock_result = DownloadResult(success=True, downloaded_files=["file.pdf"])
            mock_instance.download.return_value = mock_result
            mock_instance.cleanup = MagicMock()
            MockDownloader.return_value = mock_instance

            runner.run_test_cases([
                {"stock_code": "000001", "suffix": "research", "save_subdir": "raw/research"}
            ])

            call_args = mock_instance.download.call_args
            request = call_args[0][0]
            assert request.save_subdir == "raw/research"
