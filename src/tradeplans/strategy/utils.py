"""Utilities for working with TradePlans documents."""
import json
import os
from pathlib import Path
from tradeplans.strategy.core import DocumentLoader
from tradeplans.strategy.loader import YamlDocumentLoader, FileDocumentLoader
from tradeplans.strategy.resolver import ContractResolver


def preview_trade_plan(path: str | os.PathLike[str], *, submit: bool = False,
                       gmail_notify: bool = False) -> None:
    """Validate and preview a plan; never submit orders."""
    if submit:
        raise ValueError(
            "--submit with --plan is disabled: TradePlans execution, "
            "safeguards and recovery are not implemented"
        )
    if gmail_notify:
        raise ValueError("--gmail-notify requires a submitted order; plans are preview-only")
    plan = get_loader(path).load()
    print(json.dumps({
        "source": str(Path(path).expanduser()),
        "plan_id": plan.id,
        "strategy": plan.name,
        "entry": plan.entry.key,
        "steps": list(plan.steps),
        "status": "validated strategy hierarchy; not executable",
    }, indent=2))
    print("DRY RUN: no order submitted. TradePlan execution is not implemented.")


def get_loader(
    path: str | os.PathLike[str],
    loader: DocumentLoader | type[DocumentLoader] | str | None = None,
    *,
    resolver: ContractResolver | None = None,
) -> FileDocumentLoader:
    """Select and bind a TradePlan loader by file extension or explicit override.

    Examples:
        plan = get_loader("myplan.yaml").load()
        plan = get_loader(Path("myplan.yml")).load()
        plan = get_loader("custom.plan", loader="yaml").load()
        plan = get_loader("custom.plan", loader=YamlDocumentLoader).load()
        plan = get_loader("custom.plan", loader=YamlDocumentLoader()).load()
        plan = get_loader("spread.yaml", resolver=ContractResolver(metadata.get)).load()

    The function never interprets the path string as YAML source text.
    """
    if not isinstance(path, (str, os.PathLike)):
        raise TypeError("TradePlan path must be a string or PathLike")
    raw_path = os.fspath(path)
    if not isinstance(raw_path, str):
        raise TypeError("TradePlan paths must be text, not bytes")
    if not raw_path:
        raise ValueError("TradePlan path cannot be empty")
    file_path = Path(raw_path)

    if resolver is not None and not isinstance(resolver, ContractResolver):
        raise TypeError("resolver must be a ContractResolver")
    if loader is None:
        selected = file_path.suffix.lower().removeprefix(".")
    elif isinstance(loader, str):
        selected = loader.lower().removeprefix(".")
    elif isinstance(loader, DocumentLoader):
        if resolver is not None:
            raise ValueError("resolver cannot be combined with a loader instance")
        return FileDocumentLoader(file_path, loader)
    elif isinstance(loader, type) and issubclass(loader, DocumentLoader):
        if resolver is not None:
            if not issubclass(loader, YamlDocumentLoader):
                raise ValueError("resolver requires a YAML loader")
            return FileDocumentLoader(file_path, loader(resolver=resolver))
        return FileDocumentLoader(file_path, loader())
    else:
        raise TypeError("loader must be a format name, DocumentLoader class or instance")

    if selected in ("yaml", "yml"):
        return FileDocumentLoader(file_path, YamlDocumentLoader(resolver=resolver))
    raise ValueError(
        f"Unsupported TradePlan format {selected!r}; "
        "specify loader='yaml' or provide a DocumentLoader"
    )
