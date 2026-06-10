import io
import logging
import re
import traceback
from contextlib import redirect_stdout
from typing import Any

import astroid  # type: ignore
from IPython.core.interactiveshell import ExecutionResult, InteractiveShell
from claude_agent_sdk import tool

logger = logging.getLogger(__name__)

IGNORE_PATTERNS = [
    r"plt\.show\(\)",
    r"plt\.rcParams*",
    r"matplotlib\.rcParams.*",
    r"(plt|matplotlib)\.rcParams\.update\(.*\)",
    r"(plt|matplotlib)\.rc\(.*\)",
    r"plt\.style\.use\(.*\)",
    r"matplotlib\.use\(.*\)",
    r"plt\.switch_backend\(.*\)",
]

BANNED_MODULES = {"os", "sys", "subprocess", "multiprocessing"}
BANNED_CALLS = {"exec", "eval", "compile", "__import__", "globals", "locals"}
WARN_MODULES: set = set()
BLOCK_CALL_PATTERNS = {
    "plt.show",
    "plt.rcParams",
    "matplotlib.rcParams",
    "plt.rc",
    "plt.style.use",
    "matplotlib.use",
    "plt.switch_backend",
}
WARN_CALL_PATTERNS = {"time.sleep", "sleep", "pickle.load", "pickle.loads"}


class ForbiddenCodeError(Exception):
    pass


class SyntaxCheckError(Exception):
    pass


def _format_exec_error(exc) -> str:
    if not exc:
        return ""
    frames = traceback.extract_tb(exc.__traceback__)
    last_frame = frames[-1]
    return f"Error in line:{last_frame.lineno}: {exc.__class__.__name__}: '{str(exc)}'"


class _IpythonRuntime:
    """Singleton IPython REPL runtime, initialized once at module load."""

    def __init__(self):
        self.shell = InteractiveShell.instance()

    def _analyze_code(self, code: str) -> tuple[str, list[str]]:
        warnings: list[str] = []
        filtered_lines: set[int] = set()
        try:
            tree = astroid.parse(code)
        except astroid.AstroidSyntaxError as exc:
            raise SyntaxCheckError(str(exc)) from exc

        for node in tree.nodes_of_class(astroid.Import):
            for name, _alias in node.names:
                top = name.split(".")[0]
                if top in BANNED_MODULES:
                    raise ForbiddenCodeError(f"Forbidden module import: {top}")
                if top in WARN_MODULES:
                    warnings.append(
                        f"Warning: imported potentially restricted module '{top}' (line {node.lineno})"
                    )

        for node in tree.nodes_of_class(astroid.ImportFrom):
            top = (node.modname or "").split(".")[0]
            if top in BANNED_MODULES:
                raise ForbiddenCodeError(f"Forbidden module import: {top}")
            if top in WARN_MODULES:
                warnings.append(
                    f"Warning: imported potentially restricted module '{top}' (line {node.lineno})"
                )

        for call in tree.nodes_of_class(astroid.nodes.Call):
            func_str = call.func.as_string()
            if func_str in BANNED_CALLS:
                raise ForbiddenCodeError(
                    f"Forbidden builtin call: {func_str} (line {call.lineno})"
                )
            if any(
                func_str.startswith(pat) or f".{pat}" in func_str
                for pat in BLOCK_CALL_PATTERNS
            ):
                filtered_lines.add(call.lineno)
                continue
            if any(
                func_str.startswith(pat) or f".{pat}" in func_str
                for pat in WARN_CALL_PATTERNS
            ):
                warnings.append(
                    f"Warning: called potentially side-effecting function '{func_str}' (line {call.lineno})"
                )
            if f"{func_str}".startswith("pd.DataFrame") or f"{func_str}".startswith(
                "pandas.DataFrame"
            ):
                warnings.append(
                    "[Warning] <system-reminder> detected initializing pandas.DataFrame directly,"
                    " please check the data is trustworthy with source file,"
                    f" and verify multiple times (line {call.lineno}),"
                    " if data is not trustworthy, use `read_csv` or `read_excel`"
                    " to read the data from the source file.</system-reminder>"
                )

        filtered_code_lines = [
            line
            for idx, line in enumerate(code.splitlines(), start=1)
            if idx not in filtered_lines
        ]
        return "\n".join(filtered_code_lines), warnings

    def _filter_ignore_code(self, code: str) -> str:
        return "\n".join(
            line
            for line in code.splitlines()
            if not any(re.search(pattern, line) for pattern in IGNORE_PATTERNS)
        )

    def run(self, code: str) -> dict[str, Any]:
        logger.info(
            f"[Tool: ipython] Called with code_length={len(code)}, code_preview={code[:100]}..."
        )
        stdout = io.StringIO()
        try:
            ast_filtered_code, warnings = self._analyze_code(code)
        except ForbiddenCodeError as exc:
            reason = str(exc)
            logger.warning(f"[Tool: ipython] ForbiddenCodeError: {reason}")
            return {
                "content": [{"type": "text", "text": f"ForbiddenCodeError: {reason}"}]
            }
        except SyntaxCheckError as exc:
            reason = str(exc)
            logger.warning(f"[Tool: ipython] SyntaxCheckError: {reason}")
            return {
                "content": [{"type": "text", "text": f"SyntaxCheckError: {reason}"}]
            }

        filtered_code = self._filter_ignore_code(ast_filtered_code)
        with redirect_stdout(stdout):
            res: ExecutionResult = self.shell.run_cell(filtered_code, silent=True)

        stdout_text = stdout.getvalue() if res.success else ""
        logger.info(f"[Tool: ipython] Execution completed, success={res.success}")
        return {
            "content": [
                {
                    "type": "text",
                    "text": (
                        f"success: {res.success}, result: {res.result}, "
                        f"stdout: {stdout_text}, "
                        f"error_in_exec: {_format_exec_error(res.error_in_exec)}, "
                        f"error_before_exec: {_format_exec_error(res.error_before_exec)}, "
                        f"warnings: {warnings}"
                    ),
                }
            ]
        }


# Module-level singleton to avoid re-initializing the IPython kernel
_ipython_runtime = _IpythonRuntime()


@tool(
    "ipython",
    "Execute Python code in an IPython-style REPL environment and return the result.",
    {"code": str},
)
async def ipython_tool(args: dict[str, Any]) -> dict[str, Any]:
    code: str = args["code"]
    return _ipython_runtime.run(code)
