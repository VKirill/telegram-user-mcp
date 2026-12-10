"""Architecture guard tests enforcing module boundaries and dependency rules."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src" / "telegram_user_mcp"

FEATURE_MODULES = ("account", "messaging", "files", "export", "triggers")
ALLOWED_MODULE_EDGES: dict[str, set[str]] = {
    "account": {"messaging", "infrastructure"},
    "messaging": {"infrastructure"},
    "files": {"messaging", "infrastructure"},
    "export": {"messaging", "files", "account", "infrastructure"},
    "triggers": {"account", "messaging", "export", "infrastructure"},
}


def _iter_python_files() -> list[Path]:
    return sorted(SRC_DIR.rglob("*.py"))


def _module_parts_for_file(path: Path) -> list[str]:
    rel = path.relative_to(SRC_DIR)
    parts = list(rel.parts)
    if parts[-1] == "__init__.py":
        parts = parts[:-1]
    else:
        parts[-1] = parts[-1][:-3]
    return ["telegram_user_mcp", *parts]


def _resolve_relative_import(file_path: Path, level: int, module: str | None) -> str:
    pkg_parts = _module_parts_for_file(file_path)
    if file_path.name != "__init__.py":
        pkg_parts = pkg_parts[:-1]
    if level > len(pkg_parts):
        base: list[str] = []
    else:
        base = pkg_parts[: len(pkg_parts) - level + 1]
    if module:
        return ".".join([*base, *module.split(".")])
    return ".".join(base)


def _extract_imports(file_path: Path) -> list[tuple[str, list[str]]]:
    """Return list of (target_module, imported_names) for all imports in file_path."""
    source = file_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(file_path))
    results: list[tuple[str, list[str]]] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                results.append((alias.name, []))
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                target = _resolve_relative_import(file_path, node.level, node.module)
            else:
                target = node.module or ""
            names = [alias.name for alias in node.names]
            results.append((target, names))

    return results


def _expand_import_targets(target: str, names: list[str]) -> list[str]:
    """Return target plus qualified target.name candidates for from-imports."""
    expanded = [target] if target else []
    for name in names:
        if name == "*":
            continue
        expanded.append(f"{target}.{name}" if target else name)
    return expanded


class TestArchitecture(unittest.TestCase):
    """Verify architectural boundaries across src/telegram_user_mcp."""

    def test_infrastructure_does_not_import_features_or_apps(self) -> None:
        forbidden = set(FEATURE_MODULES) | {"server_app", "client_main"}
        infra_dir = SRC_DIR / "infrastructure"
        violations: list[str] = []

        infra_files = sorted(infra_dir.rglob("*.py"))
        self.assertIn(infra_dir / "webhooks.py", infra_files)
        for py_file in infra_files:
            rel = py_file.relative_to(SRC_DIR)
            for target, names in _extract_imports(py_file):
                parts = target.split(".")
                if parts[0] == "telegram_user_mcp":
                    if len(parts) > 1 and parts[1] in forbidden:
                        violations.append(f"{rel}: imports {target}")
                    elif len(parts) == 1 and any(n in forbidden for n in names):
                        violations.append(f"{rel}: imports {names} from {target}")

        self.assertEqual(violations, [], f"Infrastructure imports forbidden modules: {violations}")

    def test_telethon_import_restrictions(self) -> None:
        violations: list[str] = []

        for py_file in _iter_python_files():
            rel = py_file.relative_to(SRC_DIR)
            rel_str = rel.as_posix()
            is_infra_tg = rel_str.startswith("infrastructure/telegram/")
            is_gateway = py_file.name == "gateway.py"
            is_client_main = rel_str == "client_main.py"

            for target, names in _extract_imports(py_file):
                if target == "telethon" or target.startswith("telethon."):
                    if is_infra_tg or is_gateway:
                        continue
                    if is_client_main and (
                        target == "telethon.errors"
                        or (target == "telethon" and names == ["errors"])
                    ):
                        continue
                    violations.append(f"{rel_str}: imports {target}")

        self.assertEqual(violations, [], f"Forbidden telethon imports: {violations}")

    def test_models_stay_pure(self) -> None:
        forbidden_submodules = {"gateway", "services", "commands", "tools"}
        violations: list[str] = []

        for mod in FEATURE_MODULES:
            models_file = SRC_DIR / mod / "models.py"
            if not models_file.exists():
                continue
            rel_str = models_file.relative_to(SRC_DIR).as_posix()
            for target, names in _extract_imports(models_file):
                for candidate in _expand_import_targets(target, names):
                    if candidate == "telethon" or candidate.startswith("telethon."):
                        violations.append(f"{rel_str}: imports {candidate}")
                        continue
                    parts = candidate.split(".")
                    if parts[0] != "telegram_user_mcp":
                        continue
                    if len(parts) >= 3 and parts[2] in forbidden_submodules:
                        violations.append(f"{rel_str}: imports {candidate}")
                    elif len(parts) >= 2 and parts[1] == "infrastructure":
                        if candidate == "telegram_user_mcp.infrastructure.errors":
                            continue
                        if target == "telegram_user_mcp.infrastructure" and names == ["errors"]:
                            continue
                        if target == "telegram_user_mcp.infrastructure.errors":
                            continue
                        violations.append(f"{rel_str}: imports {candidate} ({names})")

        self.assertEqual(violations, [], f"models.py purity violations: {violations}")

    def test_commands_import_restrictions(self) -> None:
        violations: list[str] = []

        for mod in FEATURE_MODULES:
            cmd_file = SRC_DIR / mod / "commands.py"
            if not cmd_file.exists():
                continue
            rel_str = cmd_file.relative_to(SRC_DIR).as_posix()
            for target, names in _extract_imports(cmd_file):
                if target == "telethon" or target.startswith("telethon."):
                    violations.append(f"{rel_str}: imports {target}")
                    continue
                if target == f"telegram_user_mcp.{mod}.gateway":
                    if not names or any(not n.endswith("Gateway") for n in names):
                        violations.append(
                            f"{rel_str}: imports non-Gateway symbols {names} from {target}"
                        )

        self.assertEqual(violations, [], f"commands.py import violations: {violations}")

    def test_services_and_gateways_do_not_import_commands_or_tools(self) -> None:
        violations: list[str] = []

        for mod in FEATURE_MODULES:
            for layer in ("services.py", "gateway.py"):
                layer_file = SRC_DIR / mod / layer
                if not layer_file.exists():
                    continue
                forbidden_submodules = (
                    {"commands", "tools", "services"} if layer == "gateway.py" else {"commands", "tools"}
                )
                rel_str = layer_file.relative_to(SRC_DIR).as_posix()
                for target, names in _extract_imports(layer_file):
                    for candidate in _expand_import_targets(target, names):
                        parts = candidate.split(".")
                        if parts[0] == "telegram_user_mcp" and len(parts) >= 3:
                            if parts[2] in forbidden_submodules:
                                violations.append(f"{rel_str}: imports {candidate}")

        self.assertEqual(violations, [], f"services/gateway import violations: {violations}")

    def test_server_side_and_tools_do_not_import_client_layers(self) -> None:
        forbidden_submodules = {"gateway", "services", "commands"}
        server_files: list[Path] = [
            SRC_DIR / "server_app.py",
            SRC_DIR / "infrastructure" / "client_process.py",
            *sorted((SRC_DIR / "infrastructure" / "mcp").rglob("*.py")),
        ]
        for mod in FEATURE_MODULES:
            tools_file = SRC_DIR / mod / "tools.py"
            if tools_file.exists():
                server_files.append(tools_file)
        self.assertIn(SRC_DIR / "triggers" / "tools.py", server_files)

        violations: list[str] = []
        for py_file in server_files:
            if not py_file.exists():
                continue
            rel_str = py_file.relative_to(SRC_DIR).as_posix()
            for target, names in _extract_imports(py_file):
                for candidate in _expand_import_targets(target, names):
                    if candidate == "telethon" or candidate.startswith("telethon."):
                        violations.append(f"{rel_str}: imports {candidate}")
                        continue
                    parts = candidate.split(".")
                    if parts[0] == "telegram_user_mcp" and len(parts) >= 3:
                        if parts[2] in forbidden_submodules:
                            violations.append(f"{rel_str}: imports {candidate}")

        self.assertEqual(violations, [], f"Server-side/tools import violations: {violations}")

    def test_cross_module_imports_use_package_public_api(self) -> None:
        violations: list[str] = []

        for py_file in _iter_python_files():
            rel = py_file.relative_to(SRC_DIR)
            rel_str = rel.as_posix()
            current_mod = rel.parts[0] if len(rel.parts) > 1 else None

            for target, names in _extract_imports(py_file):
                target_parts = target.split(".")
                candidates = (
                    [target]
                    if target_parts[0] == "telegram_user_mcp" and len(target_parts) >= 3
                    else _expand_import_targets(target, names)
                )
                for candidate in candidates:
                    parts = candidate.split(".")
                    if parts[0] != "telegram_user_mcp" or len(parts) < 3:
                        continue
                    target_mod = parts[1]
                    if target_mod not in FEATURE_MODULES or current_mod == target_mod:
                        continue
                    if rel_str == "server_app.py" and parts[2] == "tools":
                        continue
                    if rel_str == "client_main.py" and parts[2] == "commands":
                        continue
                    if len(target_parts) == 2:
                        submodule_py = SRC_DIR / target_mod / f"{parts[2]}.py"
                        submodule_dir = SRC_DIR / target_mod / parts[2]
                        if not submodule_py.exists() and not submodule_dir.is_dir():
                            continue
                    violations.append(f"{rel_str}: deep cross-module import {candidate}")

        self.assertEqual(violations, [], f"Cross-module deep import violations: {violations}")

    def test_module_dependency_graph_is_acyclic_and_allowed(self) -> None:
        graph: dict[str, set[str]] = {mod: set() for mod in FEATURE_MODULES}
        disallowed: list[str] = []

        for mod in FEATURE_MODULES:
            mod_dir = SRC_DIR / mod
            for py_file in sorted(mod_dir.rglob("*.py")):
                rel_str = py_file.relative_to(SRC_DIR).as_posix()
                for target, names in _extract_imports(py_file):
                    for candidate in _expand_import_targets(target, names):
                        parts = candidate.split(".")
                        if parts[0] != "telegram_user_mcp" or len(parts) < 2:
                            continue
                        target_mod = parts[1]
                        if target_mod == mod:
                            continue
                        if target_mod in FEATURE_MODULES or target_mod == "infrastructure":
                            if target_mod not in ALLOWED_MODULE_EDGES[mod]:
                                disallowed.append(f"{rel_str}: {mod} -> {target_mod}")
                            if target_mod in FEATURE_MODULES:
                                graph[mod].add(target_mod)

        self.assertEqual(disallowed, [], f"Disallowed module edges: {disallowed}")

        # Verify acyclicity via DFS
        visiting: set[str] = set()
        visited: set[str] = set()

        def dfs(node: str) -> None:
            if node in visited:
                return
            self.assertNotIn(node, visiting, f"Cycle detected involving {node}")
            visiting.add(node)
            for nxt in graph[node]:
                dfs(nxt)
            visiting.remove(node)
            visited.add(node)

        for mod in FEATURE_MODULES:
            dfs(mod)

    def test_server_subprocess_does_not_import_telethon(self) -> None:
        env = os.environ.copy()
        src_parent = str(ROOT_DIR / "src")
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{src_parent}{os.pathsep}{existing}" if existing else src_parent

        code = (
            "import sys; "
            "import telegram_user_mcp.server_app as sa; "
            "import telegram_user_mcp.infrastructure.mcp.http; "
            "import telegram_user_mcp.infrastructure.webhooks; "
            "app = sa.build_app(local=False); "
            "assert len(app.tool_list()) == 38; "
            "assert 'telethon' not in sys.modules, 'telethon was imported in server process'"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(ROOT_DIR),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Server subprocess imported telethon or failed:\nstdout={proc.stdout}\nstderr={proc.stderr}",
        )

    def test_negative_import_forms_are_caught(self) -> None:
        import tempfile
        from unittest.mock import patch

        cases = [
            ("triggers/gateway.py", "import telegram_user_mcp.triggers.services\n", "test_services_and_gateways_do_not_import_commands_or_tools"),
            ("triggers/gateway.py", "from telegram_user_mcp.triggers import services\n", "test_services_and_gateways_do_not_import_commands_or_tools"),
            ("messaging/models.py", "import telegram_user_mcp.messaging.gateway\n", "test_models_stay_pure"),
            ("messaging/models.py", "from . import gateway\n", "test_models_stay_pure"),
            ("account/tools.py", "import telegram_user_mcp.account.services\n", "test_server_side_and_tools_do_not_import_client_layers"),
            ("account/tools.py", "from . import services\n", "test_server_side_and_tools_do_not_import_client_layers"),
            ("messaging/services.py", "import telegram_user_mcp.account\n", "test_module_dependency_graph_is_acyclic_and_allowed"),
            ("messaging/services.py", "from telegram_user_mcp import account\n", "test_module_dependency_graph_is_acyclic_and_allowed"),
            ("files/services.py", "from telegram_user_mcp.messaging import gateway\n", "test_cross_module_imports_use_package_public_api"),
        ]
        for rel_path, source, test_method in cases:
            with self.subTest(rel_path=rel_path, source=source.strip()):
                with tempfile.TemporaryDirectory() as tmp:
                    tmp_src = Path(tmp) / "src" / "telegram_user_mcp"
                    target_file = tmp_src / rel_path
                    target_file.parent.mkdir(parents=True, exist_ok=True)
                    target_file.write_text(source, encoding="utf-8")
                    (tmp_src / "messaging").mkdir(parents=True, exist_ok=True)
                    (tmp_src / "messaging" / "gateway.py").write_text("", encoding="utf-8")
                    with patch.object(sys.modules[__name__], "SRC_DIR", tmp_src):
                        with self.assertRaises(AssertionError):
                            getattr(self, test_method)()


if __name__ == "__main__":
    unittest.main()
