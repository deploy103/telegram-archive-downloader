#!/usr/bin/env python3
"""Tkinter front end for the Telegram archive downloader."""

from __future__ import annotations

import json
import os
import queue
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - dependencies are checked by the CLI too
    load_dotenv = None


PROJECT_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
CLI_SCRIPT = PROJECT_DIR / "telegram_archive_downloader.py"
CLI_EXE = PROJECT_DIR / "telegram_archive_downloader.exe"
MANIFEST_NAME = "archive_manifest.sqlite3"
SETTINGS_PATH = PROJECT_DIR / "telegram_gui_settings.json"

NAME_SOURCE_LABELS = {
    "게시글 제목 (권장)": "caption",
    "텔레그램 원본 파일명": "telegram",
    "메시지 ID": "message-id",
}


@dataclass(frozen=True)
class DownloadOptions:
    channel: str
    session: str
    output: Path
    flat_output: bool
    oldest_first: bool
    name_source: str
    limit: int | None
    concurrency: int = 3


def build_cli_command(command: str, options: DownloadOptions) -> list[str]:
    """Build an argv list without using a shell."""
    if command not in {"scan", "pull"}:
        raise ValueError(f"Unsupported GUI command: {command}")

    if getattr(sys, "frozen", False):
        if not CLI_EXE.exists():
            raise FileNotFoundError(
                f"필수 실행 파일을 찾을 수 없습니다: {CLI_EXE.name}\n"
                "TelegramArchiveDownloader 폴더 안의 파일을 함께 보관하세요."
            )
        argv = [str(CLI_EXE)]
    else:
        argv = [sys.executable, "-u", str(CLI_SCRIPT)]

    argv.extend([
        command,
        "--channel",
        options.channel,
        "--session",
        options.session,
        "--output",
        str(options.output),
        "--name-source",
        options.name_source,
    ])
    if options.flat_output:
        argv.append("--flat")
    if options.oldest_first:
        argv.append("--oldest-first")
    if options.limit is not None:
        argv.extend(("--limit", str(options.limit)))
    if command == "pull":
        argv.extend(("--concurrency", str(options.concurrency)))
    return argv


def load_defaults() -> tuple[str, str, str]:
    if load_dotenv is not None:
        load_dotenv(PROJECT_DIR / ".env", override=False)

    try:
        saved = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        saved = {}
    if not isinstance(saved, dict):
        saved = {}

    channel = os.getenv("TELEGRAM_CHANNEL") or os.getenv("CHANNEL") or saved.get("channel", "")
    session = os.getenv("TELEGRAM_SESSION") or saved.get("session", "")
    if not session:
        session = "archive_session" if (PROJECT_DIR / "archive_session.session").exists() else ".telegram_sessions/default"

    output_raw = os.getenv("DOWNLOAD_DIR") or saved.get("output", "downloads")
    output = Path(output_raw).expanduser()
    if not output.is_absolute():
        output = PROJECT_DIR / output
    return channel, session, str(output)


class TelegramArchiveGUI:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.process: subprocess.Popen[str] | None = None
        self.process_action: str | None = None
        self.pending_pull: list[str] | None = None
        self.stop_requested = False
        self.spinner_running = False
        self.events: queue.Queue[tuple[str, object]] = queue.Queue()
        self.config_widgets: list[tuple[tk.Widget, str]] = []
        self.resume_scan_at = 0.0
        self.resume_count = 0
        self.resume_bytes = 0

        channel, session, output = load_defaults()
        self.channel_var = tk.StringVar(value=channel)
        self.session_var = tk.StringVar(value=session)
        self.output_var = tk.StringVar(value=output)
        self.layout_var = tk.StringVar(value="flat")
        self.name_source_var = tk.StringVar(value="게시글 제목 (권장)")
        self.oldest_first_var = tk.BooleanVar(value=True)
        self.limit_var = tk.StringVar(value="")
        self.concurrency_var = tk.StringVar(value="3")
        self.run_status_var = tk.StringVar(value="대기 중")
        self.count_status_var = tk.StringVar(value="저장 폴더를 선택한 뒤 다운로드를 시작하세요.")

        self._build_window()
        self._build_ui()
        self._report_resume_state()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(100, self._drain_events)
        self.root.after(500, self._periodic_status_refresh)
        self._refresh_manifest_status()

    def _build_window(self) -> None:
        self.root.title("Telegram 파일 다운로더")
        self.root.geometry("900x760")
        self.root.minsize(760, 640)

        style = ttk.Style(self.root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("Title.TLabel", font=("TkDefaultFont", 16, "bold"))
        style.configure("Hint.TLabel", foreground="#555555")

    def _build_ui(self) -> None:
        outer = ttk.Frame(self.root, padding=16)
        outer.grid(row=0, column=0, sticky="nsew")
        self.root.rowconfigure(0, weight=1)
        self.root.columnconfigure(0, weight=1)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(4, weight=1)

        ttk.Label(outer, text="Telegram 채널 파일 다운로드", style="Title.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(
            outer,
            text="저장 폴더와 저장 구조를 선택한 뒤 버튼 하나로 전체 목록을 스캔하고 다운로드합니다.",
            style="Hint.TLabel",
        ).grid(row=1, column=0, sticky="w", pady=(3, 12))

        settings = ttk.LabelFrame(outer, text="다운로드 설정", padding=12)
        settings.grid(row=2, column=0, sticky="ew")
        settings.columnconfigure(1, weight=1)

        ttk.Label(settings, text="채널").grid(row=0, column=0, sticky="w", padx=(0, 10), pady=4)
        channel_entry = ttk.Entry(settings, textvariable=self.channel_var)
        channel_entry.grid(row=0, column=1, columnspan=2, sticky="ew", pady=4)
        self.config_widgets.append((channel_entry, "normal"))

        ttk.Label(settings, text="로그인 세션").grid(row=1, column=0, sticky="w", padx=(0, 10), pady=4)
        session_entry = ttk.Entry(settings, textvariable=self.session_var)
        session_entry.grid(row=1, column=1, sticky="ew", pady=4)
        session_button = ttk.Button(settings, text="파일 찾기", command=self._browse_session)
        session_button.grid(row=1, column=2, padx=(8, 0), pady=4)
        self.config_widgets.extend(((session_entry, "normal"), (session_button, "normal")))

        ttk.Label(settings, text="저장 폴더").grid(row=2, column=0, sticky="w", padx=(0, 10), pady=4)
        output_entry = ttk.Entry(settings, textvariable=self.output_var)
        output_entry.grid(row=2, column=1, sticky="ew", pady=4)
        output_entry.bind("<FocusOut>", lambda _event: self._refresh_manifest_status())
        output_button = ttk.Button(settings, text="폴더 선택", command=self._browse_output)
        output_button.grid(row=2, column=2, padx=(8, 0), pady=4)
        self.config_widgets.extend(((output_entry, "normal"), (output_button, "normal")))

        ttk.Label(settings, text="저장 구조").grid(row=3, column=0, sticky="nw", padx=(0, 10), pady=5)
        layout_frame = ttk.Frame(settings)
        layout_frame.grid(row=3, column=1, columnspan=2, sticky="w", pady=2)
        flat_radio = ttk.Radiobutton(
            layout_frame,
            text="선택한 폴더 한 곳에 모두 저장 (권장)",
            variable=self.layout_var,
            value="flat",
        )
        flat_radio.grid(row=0, column=0, sticky="w")
        dated_radio = ttk.Radiobutton(
            layout_frame,
            text="채널 / 연도 / 월 폴더로 나누기",
            variable=self.layout_var,
            value="dated",
        )
        dated_radio.grid(row=1, column=0, sticky="w", pady=(3, 0))
        self.config_widgets.extend(((flat_radio, "normal"), (dated_radio, "normal")))

        ttk.Label(settings, text="파일명 기준").grid(row=4, column=0, sticky="w", padx=(0, 10), pady=4)
        name_combo = ttk.Combobox(
            settings,
            textvariable=self.name_source_var,
            values=tuple(NAME_SOURCE_LABELS),
            state="readonly",
            width=28,
        )
        name_combo.grid(row=4, column=1, sticky="w", pady=4)
        self.config_widgets.append((name_combo, "readonly"))

        options_frame = ttk.Frame(settings)
        options_frame.grid(row=5, column=1, columnspan=2, sticky="w", pady=(3, 0))
        oldest_check = ttk.Checkbutton(
            options_frame,
            text="오래된 게시물부터 다운로드",
            variable=self.oldest_first_var,
        )
        oldest_check.grid(row=0, column=0, sticky="w")
        ttk.Label(options_frame, text="개수 제한").grid(row=0, column=1, padx=(24, 6))
        limit_entry = ttk.Entry(options_frame, textvariable=self.limit_var, width=10)
        limit_entry.grid(row=0, column=2)
        ttk.Label(options_frame, text="(비우면 전체)", style="Hint.TLabel").grid(row=0, column=3, padx=(5, 0))
        ttk.Label(options_frame, text="동시 다운로드").grid(row=1, column=1, padx=(24, 6), pady=(6, 0))
        concurrency_combo = ttk.Combobox(
            options_frame,
            textvariable=self.concurrency_var,
            values=("1", "2", "3", "4"),
            state="readonly",
            width=7,
        )
        concurrency_combo.grid(row=1, column=2, sticky="w", pady=(6, 0))
        ttk.Label(options_frame, text="(3 권장)", style="Hint.TLabel").grid(
            row=1, column=3, padx=(5, 0), pady=(6, 0)
        )
        self.config_widgets.extend(
            ((oldest_check, "normal"), (limit_entry, "normal"), (concurrency_combo, "readonly"))
        )

        ttk.Label(
            settings,
            text="같은 제목이 있으면 메시지 ID를 붙여 모든 파일을 보존합니다.",
            style="Hint.TLabel",
        ).grid(row=6, column=1, columnspan=2, sticky="w", pady=(8, 0))

        controls = ttk.Frame(outer)
        controls.grid(row=3, column=0, sticky="ew", pady=12)
        controls.columnconfigure(4, weight=1)

        self.download_button = ttk.Button(controls, text="전체 다운로드 시작", command=self._start_download)
        self.download_button.grid(row=0, column=0)
        self.scan_button = ttk.Button(controls, text="목록만 스캔", command=self._start_scan)
        self.scan_button.grid(row=0, column=1, padx=(8, 0))
        self.stop_button = ttk.Button(controls, text="중지", command=self._stop_process, state="disabled")
        self.stop_button.grid(row=0, column=2, padx=(8, 0))
        self.refresh_button = ttk.Button(controls, text="상태 새로고침", command=self._refresh_manifest_status)
        self.refresh_button.grid(row=0, column=3, padx=(8, 0))
        ttk.Label(controls, textvariable=self.run_status_var).grid(row=0, column=4, sticky="e")

        activity = ttk.Frame(outer)
        activity.grid(row=4, column=0, sticky="nsew")
        activity.columnconfigure(0, weight=1)
        activity.rowconfigure(3, weight=1)

        self.progress = ttk.Progressbar(activity, mode="determinate", maximum=1, value=0)
        self.progress.grid(row=0, column=0, sticky="ew")
        ttk.Label(activity, textvariable=self.count_status_var).grid(row=1, column=0, sticky="w", pady=(5, 8))

        log_frame = ttk.LabelFrame(activity, text="실행 로그", padding=6)
        log_frame.grid(row=3, column=0, sticky="nsew")
        log_frame.rowconfigure(0, weight=1)
        log_frame.columnconfigure(0, weight=1)
        self.log = tk.Text(log_frame, wrap="word", height=9, state="disabled")
        self.log.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(log_frame, orient="vertical", command=self.log.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.log.configure(yscrollcommand=scrollbar.set)

    def _browse_output(self) -> None:
        current = Path(self.output_var.get()).expanduser()
        initial = current if current.is_dir() else current.parent
        if not initial.is_dir():
            initial = PROJECT_DIR
        selected = filedialog.askdirectory(title="다운로드 파일을 저장할 폴더 선택", initialdir=initial)
        if selected:
            self.output_var.set(selected)
            self._save_settings()
            self._refresh_manifest_status()

    def _browse_session(self) -> None:
        selected = filedialog.askopenfilename(
            title="Telegram 세션 파일 선택",
            initialdir=PROJECT_DIR,
            filetypes=(("Telegram session", "*.session"), ("모든 파일", "*")),
        )
        if selected:
            self.session_var.set(selected)
            self._save_settings()

    def _save_settings(self) -> None:
        data = {
            "channel": self.channel_var.get().strip(),
            "session": self.session_var.get().strip(),
            "output": self.output_var.get().strip(),
        }
        try:
            temporary = SETTINGS_PATH.with_suffix(".json.tmp")
            temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(SETTINGS_PATH)
        except OSError:
            pass

    def _read_options(self) -> DownloadOptions | None:
        channel = self.channel_var.get().strip()
        session = self.session_var.get().strip()
        output_raw = self.output_var.get().strip()
        limit_raw = self.limit_var.get().strip()

        if not channel:
            messagebox.showerror("설정 확인", "다운로드할 채널을 입력하세요.")
            return None
        if not session:
            messagebox.showerror("설정 확인", "로그인 세션을 입력하거나 선택하세요.")
            return None
        if not output_raw:
            messagebox.showerror("설정 확인", "저장 폴더를 선택하세요.")
            return None

        limit: int | None = None
        if limit_raw:
            try:
                limit = int(limit_raw)
            except ValueError:
                messagebox.showerror("설정 확인", "개수 제한은 1 이상의 숫자여야 합니다.")
                return None
            if limit < 1:
                messagebox.showerror("설정 확인", "개수 제한은 1 이상의 숫자여야 합니다.")
                return None

        output = Path(output_raw).expanduser()
        if not output.is_absolute():
            output = PROJECT_DIR / output
        try:
            output.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror("저장 폴더 오류", f"저장 폴더를 만들거나 사용할 수 없습니다.\n\n{exc}")
            return None
        if not output.is_dir():
            messagebox.showerror("저장 폴더 오류", "선택한 경로가 폴더가 아닙니다.")
            return None

        session_path = Path(session).expanduser()
        if not session_path.is_absolute():
            session_path = PROJECT_DIR / session_path

        self._save_settings()

        return DownloadOptions(
            channel=channel,
            session=str(session_path),
            output=output,
            flat_output=self.layout_var.get() == "flat",
            oldest_first=self.oldest_first_var.get(),
            name_source=NAME_SOURCE_LABELS[self.name_source_var.get()],
            limit=limit,
            concurrency=int(self.concurrency_var.get()),
        )

    def _start_scan(self) -> None:
        options = self._read_options()
        if options is None:
            return
        self.stop_requested = False
        self.pending_pull = None
        self._append_log("전체 미디어 목록 스캔을 시작합니다.")
        try:
            argv = build_cli_command("scan", options)
        except OSError as exc:
            messagebox.showerror("실행 파일 오류", str(exc))
            return
        self._launch_process("scan", argv)

    def _start_download(self) -> None:
        options = self._read_options()
        if options is None:
            return

        self.stop_requested = False
        try:
            self.pending_pull = build_cli_command("pull", options)
            scan_argv = build_cli_command("scan", options)
        except OSError as exc:
            messagebox.showerror("실행 파일 오류", str(exc))
            return
        layout = "선택한 한 폴더" if options.flat_output else "채널/연도/월 폴더"
        limit = f"최대 {options.limit}개" if options.limit else "전체 파일"
        self._append_log(
            f"다운로드 준비: {limit}, 저장 방식: {layout}, 동시 다운로드: {options.concurrency}개"
        )
        manifest = options.output / MANIFEST_NAME
        if manifest.exists():
            self.pending_pull = None
            self._append_log("기존 목록을 사용해 재스캔 없이 즉시 다운로드합니다.")
            self._append_log("새 게시물을 반영하려면 먼저 '목록만 스캔'을 실행하세요.")
            self._launch_process("pull", build_cli_command("pull", options))
        else:
            self._append_log("첫 실행이므로 정확한 전체 개수를 위해 먼저 목록을 스캔합니다.")
            self._launch_process("pre_scan", scan_argv)

    def _launch_process(self, action: str, argv: list[str]) -> None:
        if self.process is not None:
            return

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env.setdefault("PYTHONIOENCODING", "utf-8")
        popen_kwargs: dict[str, object] = {
            "cwd": str(PROJECT_DIR),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
            "env": env,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            popen_kwargs["start_new_session"] = True

        try:
            process = subprocess.Popen(argv, **popen_kwargs)  # type: ignore[arg-type]
        except OSError as exc:
            self.pending_pull = None
            messagebox.showerror("실행 오류", f"다운로더를 시작하지 못했습니다.\n\n{exc}")
            return

        self.process = process
        self.process_action = action
        self._set_running(True)
        if action in {"scan", "pre_scan"}:
            self.run_status_var.set("목록 스캔 중…")
            self._start_spinner()
        else:
            self.run_status_var.set("다운로드 중…")
            self._stop_spinner()
            self._refresh_manifest_status()

        threading.Thread(target=self._read_process, args=(process, action), daemon=True).start()

    def _read_process(self, process: subprocess.Popen[str], action: str) -> None:
        if process.stdout is not None:
            for line in process.stdout:
                self.events.put(("log", line.rstrip("\r\n")))
        return_code = process.wait()
        self.events.put(("done", (action, return_code)))

    def _drain_events(self) -> None:
        try:
            while True:
                event, payload = self.events.get_nowait()
                if event == "log":
                    self._append_log(str(payload))
                elif event == "done":
                    action, return_code = payload  # type: ignore[misc]
                    self._process_finished(str(action), int(return_code))
        except queue.Empty:
            pass
        self.root.after(100, self._drain_events)

    def _process_finished(self, action: str, return_code: int) -> None:
        self.process = None
        self.process_action = None
        self._refresh_manifest_status()

        if action == "pre_scan" and return_code == 0 and not self.stop_requested and self.pending_pull:
            pull_argv = self.pending_pull
            self.pending_pull = None
            self._append_log("목록 스캔이 완료되었습니다. 파일 다운로드를 시작합니다.")
            self._launch_process("pull", pull_argv)
            return

        self.pending_pull = None
        self._set_running(False)
        self._stop_spinner()

        if self.stop_requested or return_code == 130:
            self.run_status_var.set("중지됨 — 다시 시작하면 이어받습니다")
            self._append_log("작업이 중지되었습니다. 같은 설정으로 다시 시작하면 완료 파일을 건너뜁니다.")
        elif return_code == 0:
            if action == "pull":
                self.run_status_var.set("다운로드 완료")
                self._append_log("모든 다운로드 작업이 완료되었습니다.")
            else:
                self.run_status_var.set("목록 스캔 완료")
                self._append_log("미디어 목록 스캔이 완료되었습니다.")
        else:
            self.run_status_var.set("오류 발생 — 로그 확인")
            self._append_log(f"작업이 오류 코드 {return_code}(으)로 끝났습니다.")
            messagebox.showwarning(
                "작업 확인",
                "일부 작업이 실패했거나 설정을 확인해야 합니다. 실행 로그의 마지막 내용을 확인하세요.",
            )

    def _stop_process(self) -> None:
        process = self.process
        if process is None:
            return
        self.stop_requested = True
        self.pending_pull = None
        self.stop_button.configure(state="disabled")
        self.run_status_var.set("중지 요청 중…")
        self._append_log("현재 작업을 안전하게 중지하도록 요청했습니다.")

        try:
            if os.name == "nt":
                process.terminate()
            else:
                os.killpg(process.pid, signal.SIGINT)
        except (OSError, ProcessLookupError):
            try:
                process.terminate()
            except OSError:
                pass

        self.root.after(5000, lambda current=process: self._force_stop(current))

    def _force_stop(self, process: subprocess.Popen[str]) -> None:
        if self.process is not process or process.poll() is not None:
            return
        self._append_log("중지가 지연되어 프로세스를 종료합니다.")
        try:
            if os.name == "nt":
                process.kill()
            else:
                os.killpg(process.pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass

    def _set_running(self, running: bool) -> None:
        for widget, idle_state in self.config_widgets:
            widget.configure(state="disabled" if running else idle_state)
        self.download_button.configure(state="disabled" if running else "normal")
        self.scan_button.configure(state="disabled" if running else "normal")
        self.refresh_button.configure(state="disabled" if running else "normal")
        self.stop_button.configure(state="normal" if running else "disabled")

    def _start_spinner(self) -> None:
        if self.spinner_running:
            return
        self.progress.configure(mode="indeterminate")
        self.progress.start(12)
        self.spinner_running = True

    def _stop_spinner(self) -> None:
        if self.spinner_running:
            self.progress.stop()
            self.spinner_running = False
        self.progress.configure(mode="determinate")

    def _manifest_path(self) -> Path | None:
        output_raw = self.output_var.get().strip()
        if not output_raw:
            return None
        output = Path(output_raw).expanduser()
        if not output.is_absolute():
            output = PROJECT_DIR / output
        return output / MANIFEST_NAME

    def _refresh_manifest_status(self) -> None:
        manifest = self._manifest_path()
        if manifest is None or not manifest.exists():
            self.count_status_var.set("아직 다운로드 목록이 없습니다.")
            if self.process_action not in {"scan", "pre_scan"}:
                self._stop_spinner()
                self.progress.configure(maximum=1, value=0)
            return

        try:
            with sqlite3.connect(manifest, timeout=0.2) as conn:
                rows = conn.execute("SELECT status, COUNT(*) FROM files GROUP BY status").fetchall()
        except sqlite3.Error:
            return

        counts = {str(status): int(count) for status, count in rows}
        total = sum(counts.values())
        completed = counts.get("completed", 0)
        pending = counts.get("pending", 0)
        downloading = counts.get("downloading", 0)
        failed = counts.get("failed", 0)
        resume_suffix = self._resume_suffix()
        self.count_status_var.set(
            f"전체 {total:,}개 · 완료 {completed:,}개 · 대기 {pending:,}개 · "
            f"다운로드 중 {downloading:,}개 · 실패 {failed:,}개{resume_suffix}"
        )

        if self.process_action not in {"scan", "pre_scan"}:
            self._stop_spinner()
            self.progress.configure(maximum=max(total, 1), value=completed)

    def _resume_suffix(self) -> str:
        now = time.monotonic()
        if now - self.resume_scan_at >= 10:
            self.resume_scan_at = now
            output_raw = self.output_var.get().strip()
            output = Path(output_raw).expanduser() if output_raw else None
            if output is not None and not output.is_absolute():
                output = PROJECT_DIR / output
            files = list(output.rglob("*.part")) if output is not None and output.is_dir() else []
            self.resume_count = len(files)
            self.resume_bytes = sum(path.stat().st_size for path in files if path.is_file())
        if not self.resume_count:
            return ""
        return f" · 이어받기 {self.resume_count:,}개 ({self.resume_bytes / 1024 / 1024:.1f}MiB)"

    def _report_resume_state(self) -> None:
        suffix = self._resume_suffix()
        if suffix:
            self._append_log(
                "중단된 부분 파일을 발견했습니다. 다운로드 시작 시 받은 지점부터 자동으로 이어받습니다."
            )

    def _periodic_status_refresh(self) -> None:
        if self.process is not None:
            self._refresh_manifest_status()
        self.root.after(1000, self._periodic_status_refresh)

    def _append_log(self, message: str) -> None:
        if not message:
            return
        self.log.configure(state="normal")
        self.log.insert("end", message + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _on_close(self) -> None:
        process = self.process
        if process is not None:
            close = messagebox.askyesno(
                "다운로드 중",
                "현재 작업을 중지하고 창을 닫을까요?\n완료된 파일은 보존되며 다음 실행에서 이어받을 수 있습니다.",
            )
            if not close:
                return
            try:
                if os.name == "nt":
                    process.terminate()
                else:
                    os.killpg(process.pid, signal.SIGTERM)
            except (OSError, ProcessLookupError):
                pass
        self.root.destroy()


def main() -> int:
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"GUI를 열 수 없습니다: {exc}", file=sys.stderr)
        return 1
    TelegramArchiveGUI(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
