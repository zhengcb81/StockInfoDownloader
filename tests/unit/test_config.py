"""Unit tests for config module."""
from dataclasses import FrozenInstanceError
import json
from pathlib import Path

import pytest

from src.stockinfo_dl.cli.config import (
    default_config,
    load_companies,
    load_config,
    load_settings,
)
from src.stockinfo_dl.domain import constants as C
from src.stockinfo_dl.domain.exceptions import ConfigError
from src.stockinfo_dl.domain.settings import (
    AntiCrawlerSettings,
    CninfoEndpoints,
    DEFAULT_ENDPOINTS,
    SidSettings,
)


class TestLoadConfig:
    def test_load_valid_config(self, tmp_path):
        cfg_file = tmp_path / "config.json"
        cfg_file.write_text(json.dumps({"save_dir": "/tmp/test", "max_retries": 5}))
        config = load_config(str(cfg_file))
        assert config["save_dir"] == "/tmp/test"
        assert config["max_retries"] == 5

    def test_missing_config_returns_defaults(self):
        config = load_config("/nonexistent/config.json")
        assert "save_dir" in config
        assert "max_retries" in config
        assert config["max_retries"] == 3

    def test_invalid_json_raises_error(self, tmp_path):
        cfg_file = tmp_path / "bad.json"
        cfg_file.write_text("{invalid json}")
        with pytest.raises(ConfigError):
            load_config(str(cfg_file))

    def test_defaults_merge_with_user_config(self, tmp_path):
        cfg_file = tmp_path / "partial.json"
        cfg_file.write_text(json.dumps({"save_dir": "/custom/path"}))
        config = load_config(str(cfg_file))
        assert config["save_dir"] == "/custom/path"
        # Active defaults should still be present; dead keys must not be injected
        assert "download" in config
        assert "anti_crawler" in config
        assert "logging" in config
        assert "browser" not in config
        assert "timeout_seconds" not in config
        assert "max_pages" not in config["download"]
        assert "download_delay" not in config["download"]
        assert "enabled" not in config["anti_crawler"]
        assert "base_delay" not in config["anti_crawler"]

    def test_legacy_dead_keys_in_user_config_are_accepted_for_compatibility(self, tmp_path):
        legacy = {
            "save_dir": "/custom/legacy",
            "timeout_seconds": 90,
            "browser": {"strategy": "playwright", "headless": False},
            "download": {"max_pages": 7, "discovery_max_pages": 2, "download_delay": 0.1},
            "anti_crawler": {
                "enabled": False,
                "base_delay": 2.0,
                "random_delay_range": [0.2, 0.8],
            },
        }
        cfg_file = tmp_path / "legacy.json"
        cfg_file.write_text(json.dumps(legacy), encoding="utf-8")

        loaded = load_config(str(cfg_file), required=True)
        assert loaded["save_dir"] == "/custom/legacy"
        assert loaded["timeout_seconds"] == 90
        assert loaded["browser"] == {"strategy": "playwright", "headless": False}
        assert loaded["download"]["max_pages"] == 7
        assert loaded["download"]["discovery_max_pages"] == 2
        assert loaded["download"]["download_delay"] == 0.1
        assert loaded["anti_crawler"]["enabled"] is False
        assert loaded["anti_crawler"]["base_delay"] == 2.0
        assert loaded["anti_crawler"]["random_delay_range"] == [0.2, 0.8]

        typed = load_settings(str(cfg_file), required=True)
        assert typed.save_dir == "/custom/legacy"
        assert typed.download.discovery_max_pages == 2
        assert typed.anti_crawler.random_delay_range == (0.2, 0.8)

    def test_shipped_configs_and_defaults_have_no_dead_keys(self):
        root = Path(__file__).resolve().parents[2]
        configs = [
            default_config(),
            json.loads((root / "config.json").read_text(encoding="utf-8")),
            json.loads((root / "config_template.json").read_text(encoding="utf-8")),
        ]
        for cfg in configs:
            assert "timeout_seconds" not in cfg
            assert "browser" not in cfg
            download = cfg.get("download", {})
            assert "max_pages" not in download
            assert "download_delay" not in download
            anti_crawler = cfg.get("anti_crawler", {})
            assert "enabled" not in anti_crawler
            assert "base_delay" not in anti_crawler


class TestSidSettings:
    def test_defaults_and_centralized_cninfo_endpoints(self):
        settings = SidSettings()
        assert settings.save_dir == C.DEFAULT_SAVE_DIR
        assert settings.headless is True
        assert settings.max_retries == 3
        assert settings.download.discovery_max_pages is None
        assert settings.anti_crawler.random_delay_range == C.DEFAULT_DELAY_RANGE
        assert settings.endpoints == DEFAULT_ENDPOINTS
        assert settings.endpoints.base_url == C.BASE_URL
        assert settings.endpoints.static_base_url == C.STATIC_BASE_URL
        assert settings.endpoints.announcement_api_url == C.ANNOUNCEMENT_API_URL
        assert settings.endpoints.stock_directory_url == C.STOCK_DIRECTORY_URL
        assert settings.endpoints.transport_hosts == C.CNINFO_TRANSPORT_HOSTS
        assert settings.endpoints.critical_hosts == C.CNINFO_CRITICAL_HOSTS
        assert settings.endpoints.optional_hosts == C.CNINFO_OPTIONAL_HOSTS

    @pytest.mark.parametrize(
        "bad_payload",
        [
            {"save_dir": ""},
            {"headless": "yes"},
            {"max_retries": -1},
            {"max_retries": True},
            {"download": {"discovery_max_pages": 0}},
            {"download": {"discovery_max_pages": True}},
            {"anti_crawler": {"random_delay_range": [2.0, 1.0]}},
            {"anti_crawler": {"random_delay_range": [-0.5, 1.0]}},
            {"anti_crawler": {"random_delay_range": [1.0]}},
            {"anti_crawler": {"random_delay_range": [float("nan"), 1.0]}},
            {"anti_crawler": {"random_delay_range": [0.5, float("inf")]}},
            {"anti_crawler": {"random_delay_range": [float("-inf"), 1.0]}},
            {"anti_crawler": {"random_delay_range": [True, 1.0]}},
            {"anti_crawler": {"random_delay_range": [0, 10**400]}},
            {"logging": {"level": ""}},
            {"logging": {"log_to_file": "true"}},
            {"endpoints": {"base_url": "ftp://invalid.example"}},
            {"endpoints": {"base_url": " https://www.cninfo.com.cn"}},
            {"endpoints": {"base_url": "https://www.cninfo.com.cn\n"}},
            {"endpoints": {"base_url": "https://www.cninfo.com.cn/a b"}},
            {"endpoints": {"cninfo_host": "www.cninfo.com.cn\t"}},
            {"endpoints": {"cninfo_host": "www.cninfo.com.cn\n"}},
            {"endpoints": {"transport_hosts": [" www.cninfo.com.cn"]}},
            {"endpoints": {"transport_hosts": []}},
            {"pages": "not-a-list"},
        ],
    )
    def test_invalid_settings_raise_config_error(self, bad_payload):
        with pytest.raises(ConfigError):
            SidSettings.from_mapping(bad_payload)

    def test_sid_settings_and_nested_sections_are_frozen(self):
        settings = SidSettings()
        with pytest.raises(FrozenInstanceError):
            setattr(settings, "max_retries", 9)
        with pytest.raises(FrozenInstanceError):
            setattr(settings.endpoints, "base_url", "https://other.example")
        with pytest.raises(FrozenInstanceError):
            setattr(settings.download, "discovery_max_pages", 3)

    def test_anti_crawler_direct_overflow_raises_config_error(self):
        with pytest.raises(ConfigError):
            AntiCrawlerSettings(random_delay_range=(0, 10**400))

    def test_endpoints_custom_override_validation(self):
        custom = CninfoEndpoints.from_mapping({
            "base_url": "https://mirror.example.com",
            "transport_hosts": ["mirror.example.com"],
        })
        assert custom.base_url == "https://mirror.example.com"
        assert custom.transport_hosts == frozenset({"mirror.example.com"})


class TestLoadCompanies:
    def test_basic_parsing(self, tmp_path):
        f = tmp_path / "companies.txt"
        f.write_text("300470 中密控股\n300750\n301611 珂玛科技\n", encoding="utf-8")
        companies = load_companies(str(f))
        assert len(companies) == 3
        assert companies[0] == {"stock_code": "300470", "company_name": "中密控股"}
        assert companies[1] == {"stock_code": "300750"}
        assert companies[2] == {"stock_code": "301611", "company_name": "珂玛科技"}

    def test_comments_and_blanks_skipped(self, tmp_path):
        f = tmp_path / "companies.txt"
        f.write_text("# comment\n\n  \n300470 中密控股\n# another comment\n", encoding="utf-8")
        companies = load_companies(str(f))
        assert len(companies) == 1
        assert companies[0]["stock_code"] == "300470"

    def test_empty_file(self, tmp_path):
        f = tmp_path / "companies.txt"
        f.write_text("", encoding="utf-8")
        companies = load_companies(str(f))
        assert companies == []

    def test_file_not_found(self):
        with pytest.raises(ConfigError, match="Companies file not found"):
            load_companies("/nonexistent/companies.txt")

    def test_unreadable_file_keeps_native_cause(self, tmp_path):
        """F4-SID-START-INPUT: a list that exists but cannot be read is one
        typed entry error; the native OS error stays on the chain."""
        directory = tmp_path / "list-dir"
        directory.mkdir()
        with pytest.raises(ConfigError, match="Cannot read companies file") as stop:
            load_companies(str(directory))
        assert isinstance(stop.value.__cause__, OSError)

    def test_undecodable_file_keeps_native_cause(self, tmp_path):
        f = tmp_path / "companies.txt"
        f.write_bytes(b"300470 \xff\xfe\n")
        with pytest.raises(ConfigError, match="Cannot read companies file") as stop:
            load_companies(str(f))
        assert type(stop.value.__cause__).__name__ == "UnicodeDecodeError"

    def test_trailing_whitespace_stripped(self, tmp_path):
        """Trailing whitespace on company name should be stripped."""
        f = tmp_path / "companies.txt"
        f.write_text("300470 中密控股  \n", encoding="utf-8")
        companies = load_companies(str(f))
        assert len(companies) == 1
        assert companies[0]["company_name"] == "中密控股"

    def test_tab_separator(self, tmp_path):
        """Tab separator between code and name should work."""
        f = tmp_path / "companies.txt"
        f.write_text("300470\t中密控股\n", encoding="utf-8")
        companies = load_companies(str(f))
        assert len(companies) == 1
        assert companies[0] == {"stock_code": "300470", "company_name": "中密控股"}

    def test_windows_line_endings(self, tmp_path):
        """Windows \\r\\n line endings should parse correctly."""
        f = tmp_path / "companies.txt"
        f.write_bytes(b"300470 \xe4\xb8\xad\xe5\xaf\x86\xe6\x8e\xa7\xe8\x82\xa1\r\n300750\r\n")
        companies = load_companies(str(f))
        assert len(companies) == 2
        assert companies[0] == {"stock_code": "300470", "company_name": "中密控股"}
        assert companies[1] == {"stock_code": "300750"}

    def test_file_with_only_comments(self, tmp_path):
        """File containing only comments should return empty list."""
        f = tmp_path / "companies.txt"
        f.write_text("# comment 1\n# comment 2\n", encoding="utf-8")
        companies = load_companies(str(f))
        assert companies == []


class TestConfigTemplateContract:
    """The shipped template must be a loadable, portable example.

    The template is read as a fixture; no real ``config.json`` is written and
    no download is attempted.
    """

    TEMPLATE = Path(__file__).resolve().parents[2] / "config_template.json"

    def test_template_loads_and_keeps_its_declared_pages(self):
        config = load_config(str(self.TEMPLATE))

        assert [page["suffix"] for page in config["pages"]] == [
            "latestAnnouncement",
            "periodicReports",
            "research",
        ]

    def test_template_output_directory_is_not_a_host_specific_absolute_path(self):
        config = load_config(str(self.TEMPLATE))
        save_dir = config["save_dir"]

        assert not Path(save_dir).is_absolute()
        assert not save_dir.startswith(("/", "\\"))
        assert ":" not in save_dir

    def test_template_subdirectories_are_valid_relative_components(self):
        from src.stockinfo_dl.adapters.download_inventory import subdir_components

        config = load_config(str(self.TEMPLATE))
        for page in config["pages"]:
            subdir = page.get("save_subdir")
            if subdir is None:
                continue
            assert subdir_components(subdir) == tuple(subdir.split("/"))
