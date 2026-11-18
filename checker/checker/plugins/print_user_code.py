from pathlib import Path

from checker.plugins import PluginABC, PluginOutput
from checker.exceptions import PluginExecutionFailed


class PrintUserCodePlugin(PluginABC):
    """Print student's source code."""

    name = "print_user_code"

    class Args(PluginABC.Args):
        origin: str
        patterns: list[str] = ["**/*"]
        max_size: int = 100_000

    def _run(self, args: Args, *, verbose=False) -> PluginOutput:
        root = Path(args.origin).resolve()

        if not root.is_dir():
            raise PluginExecutionFailed(
                f"Directory does not exist: {root}"
            )

        if args.max_size <= 0:
            raise PluginExecutionFailed(
                "max_size must be positive"
            )

        files = []

        for pattern in args.patterns:
            files.extend(root.glob(pattern))

        files = sorted(set(files))

        output = []

        for file_path in files:
            if not file_path.is_file():
                continue

            if file_path.is_symlink():
                continue

            try:
                resolved = file_path.resolve()
                resolved.relative_to(root)
            except ValueError:
                continue

            if file_path.stat().st_size > args.max_size:
                output.append(
                    f"--- {file_path.relative_to(root)} ---\n"
                    "[File is too large]"
                )
                continue

            try:
                code = file_path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue

            output.append(
                f"--- {file_path.relative_to(root)} ---\n"
                f"{code}"
            )

        if not output:
            return PluginOutput(
                output="No source files found",
                percentage=1.0,
            )

        return PluginOutput(
            output="\n\n".join(output),
            percentage=1.0,
        )
