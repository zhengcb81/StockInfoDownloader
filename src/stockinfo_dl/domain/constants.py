"""Application constants — all hardcoded values in one place."""

# ── Hosts & URLs ──────────────────────────────────────────────────────
CNINFO_HOST = "www.cninfo.com.cn"
CNINFO_STATIC_HOST = "static.cninfo.com.cn"
CNINFO_BARE_HOST = "cninfo.com.cn"
CNINFO_CRITICAL_HOSTS = (CNINFO_HOST, CNINFO_STATIC_HOST)
CNINFO_OPTIONAL_HOSTS = (CNINFO_BARE_HOST,)
CNINFO_TRANSPORT_HOSTS = frozenset({CNINFO_STATIC_HOST, CNINFO_HOST})

BASE_URL = f"https://{CNINFO_HOST}"
BASE_REFERER_URL = f"{BASE_URL}/"
STATIC_BASE_URL = f"https://{CNINFO_STATIC_HOST}"
DETAIL_PAGE_PATH = "/new/disclosure/detail"
DETAIL_PAGE_BASE = f"{BASE_URL}{DETAIL_PAGE_PATH}"
STOCK_PAGE_PATH = "/new/disclosure/stock"
STOCK_PAGE_BASE = f"{BASE_URL}{STOCK_PAGE_PATH}"
ANNOUNCEMENT_API_PATH = "/new/hisAnnouncement/query"
ANNOUNCEMENT_API_URL = f"{BASE_URL}{ANNOUNCEMENT_API_PATH}"
STOCK_DIRECTORY_PATH = "/new/data/szse_stock.json"
STOCK_DIRECTORY_URL = f"{BASE_URL}{STOCK_DIRECTORY_PATH}"

STOCK_PAGE_URL_TEMPLATE = (
    f"{STOCK_PAGE_BASE}"
    "?stockCode={stock_code}&orgId={org_id}"
)
SEARCH_URL_TEMPLATE = (
    f"{BASE_URL}/new/fulltextSearch"
    "?notautosubmit=&keyWord={stock_code}"
)
STOCK_NAME_API_TEMPLATE = (
    "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
    "?param={exchange}{stock_code},day,,,1,qfq"
)

# ── Timeouts (seconds) ───────────────────────────────────────────────
PAGE_LOAD_TIMEOUT = 30
ELEMENT_WAIT_TIMEOUT = 10
DOWNLOAD_TIMEOUT = 60
PAGE_LOAD_CHECK_INTERVAL = 2
PAGE_LOAD_MAX_ATTEMPTS = 5
SPA_TAB_SWITCH_WAIT = 2
SPA_CONTENT_WAIT = 3
CONTENT_LOAD_WAIT = 3
PAGINATION_WAIT = 3
DOM_CONTENT_WAIT = 2       # browser.py: wait after domcontentloaded before finding button
POST_DOWNLOAD_WAIT = 1     # downloader.py: sleep after download attempt
INTER_COMPANY_DELAY = 2   # main.py: delay between sequential companies

# ── Selectors ─────────────────────────────────────────────────────────
DETAIL_LINKS_XPATH = "//a[contains(@href, '/new/disclosure/detail')]"
NEXT_PAGE_CSS = "button.btn-next:not([disabled])"
LAST_PAGE_CSS = ".btn-last"
PREV_PAGE_CSS = "button.btn-prev:not([disabled])"

# ── Anti-crawler ──────────────────────────────────────────────────────
USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:127.0) Gecko/20100101 "
    "Firefox/127.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:127.0) Gecko/20100101 "
    "Firefox/127.0",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36 Edg/127.0.0.0",
]
DEFAULT_DELAY_RANGE = (0.5, 2.0)  # Random delay between requests

# ── Files ─────────────────────────────────────────────────────────────
DEFAULT_MAPPING_FILE = "stock_orgid_mapping.json"
DEFAULT_SAVE_DIR = "downloads"
DEFAULT_LOG_DIR = "logs"
MIN_FILE_SIZE = 100  # bytes — files smaller are considered failed downloads
