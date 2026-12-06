"""Compatibility import for the owned cli.company_wiki_adapter_cli interface."""

from .stockinfo_dl.cli.company_wiki_adapter_cli import (
    ADAPTER_NAME,
    ADAPTER_VERSION,
    AcquisitionBudgetExceeded,
    AdapterDiscoveryRequest,
    DiagnosticArgumentParser,
    DisclosureCandidate,
    ProviderAcquisitionBudget,
    RunReceipt,
    SCHEMA_VERSION,
    StockInfoCompanyWikiAdapter,
    asdict,
    capture_steps,
    command_sink,
    diagnostic_file_failed,
    diagnostic_notice,
    entry_logging,
    establish_identity,
    exception_types,
    implementation_version,
    legacy_cleanup_console,
    load_config,
    log,
    machine_logging,
    main,
    redact,
    redirect_stdout,
    setup_config_logging,
    state_root,
)


__all__ = [
    "ADAPTER_NAME",
    "ADAPTER_VERSION",
    "AcquisitionBudgetExceeded",
    "AdapterDiscoveryRequest",
    "DiagnosticArgumentParser",
    "DisclosureCandidate",
    "ProviderAcquisitionBudget",
    "RunReceipt",
    "SCHEMA_VERSION",
    "StockInfoCompanyWikiAdapter",
    "asdict",
    "capture_steps",
    "command_sink",
    "diagnostic_file_failed",
    "diagnostic_notice",
    "entry_logging",
    "establish_identity",
    "exception_types",
    "implementation_version",
    "legacy_cleanup_console",
    "load_config",
    "log",
    "machine_logging",
    "main",
    "redact",
    "redirect_stdout",
    "setup_config_logging",
    "state_root",
]

if __name__ == "__main__":
    from .stockinfo_dl.observability.entrypoint import bootstrap

    bootstrap()
    raise SystemExit(main())
