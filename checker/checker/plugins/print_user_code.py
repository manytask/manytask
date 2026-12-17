from fnmatch import fnmatchcase
from pathlib import Path

import requests

from checker.plugins import PluginABC, PluginOutput
from checker.exceptions import PluginExecutionFailed


class PrintTaskFilesPlugin(PluginABC):
    """Analyze student solution using Ollama."""

    name = "LLM Review"

    class Args(PluginABC.Args):
        student_root: str
        reference_root: str
        task_path: str

        assignment_file: str = "README.md"
        solution_patterns: list[str] = ["**/*.py"]
        exclude_patterns: list[str] = ["test_*.py"]

        max_lines: int = 50
        max_file_size: int = 1_000_000

        ollama_url: str = "http://host.lima.internal:11434/api/chat"
        model: str = "qwen3:8b"
        timeout_seconds: int = 300

    @staticmethod
    def _get_task_dir(
        root_value: str,
        task_path: str,
        label: str,
        required: bool = True,
    ) -> Path | None:

        try:
            root = Path(root_value).resolve(strict=True)

            if not root.is_dir():
                raise ValueError("Root is not a directory")

            relative_path = Path(task_path)

            if relative_path.is_absolute() or ".." in relative_path.parts:
                raise ValueError("Invalid task path")

            candidate = root / relative_path

            if candidate.is_symlink():
                raise ValueError("Symbolic links are not allowed")

            try:
                task_dir = candidate.resolve(strict=True)

            except FileNotFoundError:
                if not required:
                    return None
                raise

            task_dir.relative_to(root)

            if not task_dir.is_dir():
                raise ValueError("Task path is not a directory")

            return task_dir

        except FileNotFoundError as error:
            if not required:
                return None

            raise PluginExecutionFailed(
                f"Cannot locate {label} task directory: {error}"
            ) from error

        except (OSError, ValueError) as error:
            raise PluginExecutionFailed(
                f"Cannot locate {label} task directory: {error}"
            ) from error

    @staticmethod
    def _read_first_lines(
        file_path: Path,
        allowed_root: Path,
        max_lines: int,
        max_file_size: int,
        optional: bool = False,
    ) -> str | None:

        if file_path.is_symlink():
            raise PluginExecutionFailed(
                f"Symbolic links are not allowed: {file_path.name}"
            )

        try:
            resolved = file_path.resolve(strict=True)

        except FileNotFoundError:
            if optional:
                return None

            raise PluginExecutionFailed(
                f"Required file not found: {file_path}"
            )

        try:
            resolved.relative_to(allowed_root)

            if not resolved.is_file():
                raise ValueError("Not a regular file")

            if resolved.stat().st_size > max_file_size:
                raise ValueError("File is too large")

            lines = []

            with resolved.open("r", encoding="utf-8") as file:
                for _ in range(max_lines):
                    line = file.readline()

                    if not line:
                        break

                    lines.append(line.rstrip("\r\n"))

                has_more = bool(file.readline())

            content = "\n".join(lines)

            if not lines:
                content = "[Empty file]"

            if has_more:
                content += (
                    f"\n\n... [Only first {max_lines} lines shown]"
                )

            return content

        except (OSError, ValueError, UnicodeDecodeError) as error:
            raise PluginExecutionFailed(
                f"Cannot read {file_path.name}: {error}"
            ) from error

    def _collect_files(
        self,
        task_dir: Path,
        args: Args,
        required: bool = False,
    ) -> list[str]:

        files = set()

        for pattern in args.solution_patterns:
            files.update(task_dir.glob(pattern))

        output = []

        for file_path in sorted(files):

            if file_path.is_symlink() or not file_path.is_file():
                continue

            relative_path = file_path.relative_to(task_dir).as_posix()

            excluded = any(
                fnmatchcase(relative_path, pattern)
                or fnmatchcase(file_path.name, pattern)
                for pattern in args.exclude_patterns
            )

            if excluded:
                continue

            content = self._read_first_lines(
                file_path,
                task_dir,
                args.max_lines,
                args.max_file_size,
            )

            output.append(
                f"File: {relative_path}\n{content}"
            )

        if required and not output:
            raise PluginExecutionFailed(
                f"No student source files found in {task_dir}"
            )

        return output

    @staticmethod
    def _build_prompt(
        assignment: str,
        student_files: list[str],
        reference_files: list[str],
    ) -> str:

        student_code = "\n\n".join(student_files)

        if reference_files:
            reference_code = "\n\n".join(reference_files)
        else:
            reference_code = "[Дополнительный материал не предоставлен]"

        return f"""
Ты — опытный преподаватель.

Твоя задача — дать студенту образовательную обратную связь
по его программному решению.

ВАЖНЫЙ КОНТЕКСТ:

Решение студента уже успешно прошло автоматические тесты.
Считай его функционально корректным в рамках проверенных
требований задания.

Не нужно:
- Повторно проверять правильность решения.
- Искать гипотетические ошибки.
- Проверять граничные случаи.
- Предлагать дополнительные тесты.
- Придумывать недостатки.
- Критиковать отсутствие проверок, не предусмотренных условием.

ТВОЯ ЗАДАЧА:

Выделить только сильные и слабые стороны решения студента.

Обращай внимание на:
- Читаемость кода.
- Понятность структуры.
- Лаконичность.
- Именование переменных и функций.
- Использование возможностей Python.
- Качество организации кода.
- Излишнюю сложность, если она действительно присутствует.
- Понятность и поддерживаемость решения.

ПРАВИЛА АНАЛИЗА:

- Ориентируйся на условие задания.
- Учитывай предоставленный дополнительный материал.
- Не упоминай дополнительные материалы и внутренние источники.
- Не сравнивай решение студента с другими реализациями.
- Не требуй использования конкретного алгоритма,
  если условие допускает разные подходы.
- Не предлагай переписывать корректное решение
  без веской образовательной причины.
- Не придумывай замечания ради объёма.
- Если существенных недостатков нет, прямо скажи об этом.
- Не считай лаконичность и понятность структур за сильные стороны

СТРОГИЙ ЗАПРЕТ НА НАПИСАНИЕ КОДА:

В комментариях студенту запрещено приводить код.

Нельзя:
- Оценивать эталоное решение
- Писать фрагменты кода.
- Использовать блоки кода.
- Приводить примеры программ.
- Использовать псевдокод.
- Приводить сигнатуры функций.
- Показывать примеры синтаксиса.
- Предлагать готовые реализации.
- Цитировать строки исходного кода.

Все объяснения и рекомендации должны быть сформулированы
исключительно словами.

СТИЛЬ:

- Пиши только на русском языке.
- Обращайся к студенту на «ты».
- Будь доброжелательным и профессиональным.
- Формулируй мысли конкретно.
- Не используй чрезмерную похвалу.
- Не добавляй формальные вступления и заключения.
- Избегай повторов.

ФОРМАТ ОТВЕТА:

### Сильные стороны

Перечисли конкретные достоинства решения.

Выбирай только те достоинства, которые действительно
присутствуют в решении.

### Слабые стороны

Перечисли только реальные недостатки, относящиеся
к читаемости, структуре или качеству кода.

Если существенных недостатков нет, напиши:
«Существенных слабых сторон не обнаружено».

В недостатки также входитнесоответствие с условием. 
Например, просили написать итеративную версию, а студент написал рекурсивную

ДОПОЛНИТЕЛЬНЫЕ ТРЕБОВАНИЯ:

- Не добавляй других разделов.
- Не упоминай дополнительные материалы.
- Не раскрывай внутренний контекст анализа.
- Не пересказывай условие задания.
- Не объясняй пошагово работу программы.
- Не приводи код ни в каком виде.
- Не проверяй граничные случаи.
- Не придумывай ошибки.


После своих выводов напиши условие задачи и решение, которое ты комментировал
==============================
УСЛОВИЕ ЗАДАНИЯ
==============================

{assignment}

==============================
РЕШЕНИЕ СТУДЕНТА
==============================

{student_code}

==============================
ЭТАЛОННОЕ РЕШЕНИЕ
==============================

{reference_code}

==============================

Сформируй обратную связь строго в установленном формате.
"""

    def _run(self, args: Args, *, verbose=False) -> PluginOutput:

        if args.max_lines <= 0:
            raise PluginExecutionFailed(
                "max_lines must be positive"
            )

        if args.max_file_size <= 0:
            raise PluginExecutionFailed(
                "max_file_size must be positive"
            )

        if args.timeout_seconds <= 0:
            raise PluginExecutionFailed(
                "timeout_seconds must be positive"
            )

        assignment_path = Path(args.assignment_file)

        if (
            assignment_path.is_absolute()
            or ".." in assignment_path.parts
        ):
            raise PluginExecutionFailed(
                "Invalid assignment file path"
            )

        student_task_dir = self._get_task_dir(
            args.student_root,
            args.task_path,
            "student",
        )

        reference_task_dir = self._get_task_dir(
            args.reference_root,
            args.task_path,
            "reference",
            required=False,
        )

        assignment = None

        if reference_task_dir is not None:
            assignment = self._read_first_lines(
                reference_task_dir / assignment_path,
                reference_task_dir,
                args.max_lines,
                args.max_file_size,
                optional=True,
            )

        if assignment is None:
            assignment = self._read_first_lines(
                student_task_dir / assignment_path,
                student_task_dir,
                args.max_lines,
                args.max_file_size,
                optional=True,
            )

        if assignment is None:
            raise PluginExecutionFailed(
                f"README not found in either repository: "
                f"{args.task_path}/{args.assignment_file}"
            )

        student_files = self._collect_files(
            student_task_dir,
            args,
            required=True,
        )

        reference_files = []

        if reference_task_dir is not None:
            reference_files = self._collect_files(
                reference_task_dir,
                args,
                required=False,
            )

        prompt = self._build_prompt(
            assignment=assignment,
            student_files=student_files,
            reference_files=reference_files,
        )

        data = {
            "model": args.model,
            "messages": [
                {
                    "role": "user",
                    "content": prompt,
                }
            ],
            "stream": False,
        }

        try:
            response = requests.post(
                args.ollama_url,
                json=data,
                timeout=args.timeout_seconds,
            )

            response.raise_for_status()

        except requests.RequestException as error:
            details = ""

            if error.response is not None:
                details = error.response.text[:1000]

            raise PluginExecutionFailed(
                f"Ollama request failed: {error}. {details}"
            ) from error

        try:
            result = response.json()

            if not isinstance(result, dict):
                raise ValueError(
                    "Response is not a JSON object"
                )

            message = result.get("message")

            if not isinstance(message, dict):
                raise ValueError(
                    "Missing message object"
                )

            content = message.get("content")

            if (
                not isinstance(content, str)
                or not content.strip()
            ):
                raise ValueError(
                    "Ollama returned empty content"
                )

        except (ValueError, TypeError, AttributeError) as error:
            raise PluginExecutionFailed(
                f"Invalid Ollama response: {error}"
            ) from error

        return PluginOutput(
            output=content.strip(),
            percentage=1.0,
        )
