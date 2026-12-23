"""Guarda de empacotamento: imports dinâmicos de agentos precisam entrar no bundle.

O PyInstaller não enxerga ``importlib.import_module("agentos....")``. Na 0.13.0 o
scheduler congelado caiu com ModuleNotFoundError em
``agentos.persistence.postgres.memory_promotion`` por causa disso.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "packaging" / "orin.spec"
SRC = ROOT / "src" / "agentos"


def test_orin_spec_collects_all_agentos_submodules() -> None:
    spec = SPEC.read_text(encoding="utf-8")
    assert re.search(r'collect_submodules\(\s*["\']agentos["\']', spec), (
        "orin.spec precisa de *collect_submodules('agentos') em hiddenimports: "
        "módulos carregados via importlib.import_module não são detectados pelo PyInstaller"
    )


def test_dynamic_agentos_imports_point_to_existing_modules() -> None:
    pattern = re.compile(r'import_module\(\s*["\'](agentos\.[\w.]+)["\']\s*\)')
    found = []
    for path in SRC.rglob("*.py"):
        for name in pattern.findall(path.read_text(encoding="utf-8")):
            found.append(name)
            rel = Path(*name.split("."))
            assert (ROOT / "src" / rel).with_suffix(".py").is_file() or (
                ROOT / "src" / rel / "__init__.py"
            ).is_file(), f"import dinâmico aponta para módulo inexistente: {name}"
    assert "agentos.persistence.postgres.memory_promotion" in found


def test_orin_spec_bundles_tinycss2_webencodings_and_theme_contracts() -> None:
    spec = SPEC.read_text(encoding="utf-8")
    assert '"tinycss2"' in spec and re.search(r'collect_submodules\(\s*["\']tinycss2["\']', spec), (
        "orin.spec precisa incluir tinycss2 em hiddenimports (import tardio em agentos.themes.css_filter)"
    )
    assert '"webencodings"' in spec and re.search(r'collect_submodules\(\s*["\']webencodings["\']', spec), (
        "orin.spec precisa incluir webencodings em hiddenimports (dependência de tinycss2)"
    )
    assert '"agentos/themes/contract"' in spec, (
        "orin.spec precisa incluir src/agentos/themes/contract em datas para os JSON de contrato"
    )
    contract_dir = SRC / "themes" / "contract"
    for filename in ("theme.schema.json", "tokens.json", "parts.json"):
        assert (contract_dir / filename).is_file(), f"JSON de contrato ausente: {filename}"


def test_orin_spec_bundles_the_example_themes() -> None:
    assert '"agentos/themes/presets"' in SPEC.read_text(encoding="utf-8")
    presets = SRC / "themes" / "presets"
    assert sorted(p.name for p in presets.iterdir()) == ["aconchegante", "manga", "neon", "pixel"]
    assert all((preset / "theme.json").is_file() for preset in presets.iterdir())


def test_python_package_declares_the_theme_data_files() -> None:
    """The server image runs `pip install .`; a data file missing from package-data breaks themes only there."""
    import tomllib

    patterns = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["setuptools"]["package-data"]["agentos"]
    declared = {path for pattern in patterns for path in SRC.glob(pattern)}
    needed = {p for folder in ("contract", "presets") for p in (SRC / "themes" / folder).rglob("*") if p.is_file()}
    assert needed - declared == set()
