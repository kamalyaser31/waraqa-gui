"""Accessible single-window PySide6 desktop GUI for Waraqa Arabic OCR CLI."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QDesktopServices,
    QKeyEvent,
    QKeySequence,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressDialog,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from updater import (
    APP_VERSION,
    ReleaseInfo,
    UpdateError,
    check_latest_release,
    download_and_verify_release,
    is_dir_writable,
    launch_update_script,
)
from waraqa_runner import (
    AVAILABLE_VERSIONS,
    DEFAULT_VERSION,
    DEFAULT_WORKERS,
    IMAGE_SUFFIXES,
    PDF_SUFFIXES,
    AppSettings,
    BookJobRequest,
    JobMetrics,
    LineJobRequest,
    build_book_command,
    build_line_command,
    build_process_env,
    clean_text,
    detect_offline_model_hint,
    diff_help_flags,
    extract_page_number,
    format_help_report,
    format_performance_report,
    load_settings,
    parse_help_flags,
    parse_output_paths,
    parse_progress_line,
    recommended_max_workers,
    resolve_effective_output_dir,
    resolve_waraqa_exe,
    save_last_dirs,
    save_settings,
    split_stream_chunks,
)


def _get_app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


APP_DIR = _get_app_dir()
CONFIG_PATH = APP_DIR / "config.ini"
BOOK_FILE_FILTER = "كتب PDF وصور (*.pdf *.png *.jpg *.jpeg *.bmp *.tif *.tiff *.webp)"
IMAGE_FILE_FILTER = "صور (*.png *.jpg *.jpeg *.bmp *.tif *.tiff *.webp)"
ONNX_FILE_FILTER = "نماذج ONNX (*.onnx)"


def play_alert_sound(sound_kind: str, muted: bool) -> None:
    """Play a subtle Windows system beep unless muted or unavailable."""
    if muted or os.name != "nt":
        return
    try:
        import winsound

        flag = winsound.MB_OK if sound_kind == "success" else winsound.MB_ICONHAND
        winsound.MessageBeep(flag)
    except (ImportError, OSError, RuntimeError):
        return


def terminate_process_tree(proc: QProcess) -> None:
    """Stop a QProcess and any multiprocessing worker children cleanly on Windows."""
    if proc.state() == QProcess.ProcessState.NotRunning:
        return
    pid = int(proc.processId())
    if os.name == "nt" and pid > 0:
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(pid)],
                creationflags=subprocess.CREATE_NO_WINDOW,
                capture_output=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    if proc.state() != QProcess.ProcessState.NotRunning:
        proc.kill()


def _create_buddy_label(text: str, target: QWidget) -> QLabel:
    label = QLabel(text)
    label.setBuddy(target)
    return label


def _add_form_field(form: QFormLayout, label_text: str, control: QWidget) -> None:
    control.setAccessibleName(label_text.rstrip(":："))
    form.addRow(_create_buddy_label(label_text, control), control)


def _add_browse_row(
    form: QFormLayout,
    label_text: str,
    line_edit: QLineEdit,
    button: QPushButton,
) -> None:
    clean_label = label_text.rstrip(":：")
    line_edit.setAccessibleName(clean_label)
    button.setAccessibleName(f"استعراض {clean_label}")
    row = QHBoxLayout()
    row.addWidget(line_edit, stretch=1)
    row.addWidget(button)
    form.addRow(_create_buddy_label(label_text, line_edit), row)


def _make_button(label: str, accessible_name: str | None = None) -> QPushButton:
    button = QPushButton(label)
    button.setAccessibleName(accessible_name or label)
    return button


def _decode_bytes(raw_bytes: object) -> str:
    return bytes(raw_bytes).decode("utf-8", errors="replace")


def _apply_process_env(proc: QProcess, hub_repo: str) -> None:
    qenv = QProcessEnvironment()
    for key, env_val in build_process_env(hub_repo=hub_repo).items():
        qenv.insert(key, env_val)
    proc.setProcessEnvironment(qenv)


def _hide_child_console(proc: QProcess) -> None:
    """Prevent console window flashes when launching bundled waraqa.exe on Windows."""
    if os.name != "nt":
        return
    modifier = getattr(proc, "setCreateProcessArgumentsModifier", None)
    if modifier is None:
        return

    def _apply_flag(args: object) -> None:
        flags = getattr(args, "flags", 0)
        args.flags = flags | subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]

    try:
        modifier(_apply_flag)
    except (AttributeError, TypeError):
        return


class FileDropListWidget(QListWidget):
    """Keyboard- and screen-reader-friendly file list with filtered drag-and-drop."""

    files_changed = Signal()
    drop_rejected = Signal(str)

    def __init__(self, allowed_suffixes: frozenset[str], accessible_name: str) -> None:
        super().__init__()
        self._allowed_suffixes = allowed_suffixes
        self.setAcceptDrops(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setAccessibleName(accessible_name)
        self.setAccessibleDescription(
            "يمكن سحب الملفات وإفلاتها هنا، أو استخدام زر الإضافة، ومفتاح Delete للحذف."
        )

    def paths(self) -> list[str]:
        return [self.item(idx).text() for idx in range(self.count())]

    def add_paths(self, candidates: Sequence[str]) -> int:
        existing = {str(Path(p)).casefold() for p in self.paths()}
        added_count = 0
        rejected: list[str] = []
        for raw_path in candidates:
            cleaned = clean_text(raw_path)
            if not cleaned:
                continue
            path_obj = Path(cleaned)
            if path_obj.suffix.lower() not in self._allowed_suffixes:
                rejected.append(path_obj.name)
                continue
            key = str(path_obj).casefold()
            if key in existing:
                continue
            existing.add(key)
            self.addItem(QListWidgetItem(str(path_obj)))
            added_count += 1
        if added_count:
            self.files_changed.emit()
        if rejected:
            self.drop_rejected.emit("ملفات غير مدعومة تُجاهلت: " + "، ".join(rejected))
        return added_count

    def remove_selected(self) -> None:
        selected_rows = sorted(
            {idx.row() for idx in self.selectedIndexes()}, reverse=True
        )
        if not selected_rows:
            return
        for row in selected_rows:
            self.takeItem(row)
        self.files_changed.emit()

    def clear_all(self) -> None:
        if self.count() == 0:
            return
        self.clear()
        self.files_changed.emit()

    def dragEnterEvent(self, event) -> None:  # type: ignore[override]
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:  # type: ignore[override]
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:  # type: ignore[override]
        local_paths = [
            url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()
        ]
        self.add_paths(local_paths)
        event.acceptProposedAction()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self.remove_selected()
            return
        super().keyPressEvent(event)


class WaraqaMainWindow(QMainWindow):
    """Single-window Arabic RTL interface organized around fast daily tasks."""

    _update_check_done = Signal(object, str, bool)
    _update_progress = Signal(int, int)
    _update_download_done = Signal(object, object, str)

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"ورقة — واجهة التحويل الضوئي v{APP_VERSION}")
        self.resize(780, 680)

        self._settings = load_settings(CONFIG_PATH)
        self._active_mode = ""
        self._user_stopped = False
        self._update_checking = False
        self._update_downloading = False
        self._update_cancel_event = threading.Event()
        self._update_dialog: QProgressDialog | None = None
        self._last_update_pct = -1
        self._stdout_buf = ""
        self._stderr_buf = ""
        self._stdout_full = ""
        self._stderr_full = ""
        self._help_stdout = ""
        self._help_stderr = ""
        self._current_out_dir: Path | None = None
        self._current_cwd: Path | None = None
        self._run_started_at = 0.0
        self._run_version = DEFAULT_VERSION
        self._run_workers = DEFAULT_WORKERS
        self._run_items_count = 0
        self._pages_seen = 0

        self._job_process = QProcess(self)
        self._help_process = QProcess(self)
        _hide_child_console(self._job_process)
        _hide_child_console(self._help_process)

        self._book_tab = self._build_book_tab()
        self._line_tab = self._build_line_tab()
        self._result_tab = self._build_result_tab()
        self._settings_tab = self._build_settings_tab()

        self.tabs = QTabWidget()
        self.tabs.setAccessibleName("أقسام التطبيق")
        self.tabs.addTab(self._book_tab, "تحويل كتاب")
        self.tabs.addTab(self._line_tab, "قراءة سطر")
        self.tabs.addTab(self._result_tab, "Result")
        self.tabs.addTab(self._settings_tab, "الإعدادات")
        self.setCentralWidget(self.tabs)

        self._apply_settings_to_ui(self._settings)
        self._configure_tab_order()
        self._connect_signals()
        self._register_shortcuts()
        self._update_detected_exe_label()
        self._update_output_action_buttons()
        self._update_line_action_buttons()

        QTimer.singleShot(0, self.run_help_check)
        if self._settings.auto_update:
            QTimer.singleShot(1500, lambda: self.start_update_check(manual=False))

    def _build_book_tab(self) -> QWidget:
        tab = QWidget()
        root = QVBoxLayout(tab)

        self.book_files_list = FileDropListWidget(
            PDF_SUFFIXES | IMAGE_SUFFIXES, "ملف الكتاب أو صور الصفحات"
        )
        self.book_add_btn = _make_button("إضافة PDF أو صور…")
        self.book_remove_btn = _make_button("حذف المحدد", "حذف الملفات المحددة")
        self.book_clear_btn = _make_button("مسح", "مسح قائمة ملفات الكتاب")
        root.addWidget(
            _create_buddy_label(
                "ملف PDF واحد أو صور صفحات لكتاب واحد:", self.book_files_list
            )
        )
        root.addWidget(self.book_files_list, stretch=1)
        files_bar = QHBoxLayout()
        files_bar.addWidget(self.book_add_btn)
        files_bar.addWidget(self.book_remove_btn)
        files_bar.addWidget(self.book_clear_btn)
        root.addLayout(files_bar)

        form = QFormLayout()
        self.pages_edit = QLineEdit()
        self.pages_edit.setPlaceholderText("مثال: 1-20,25 — فارغ لتحويل الكتاب كله")
        _add_form_field(form, "نطاق الصفحات:", self.pages_edit)

        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("اختياري — الافتراضي اسم الملف")
        _add_form_field(form, "عنوان الكتاب:", self.title_edit)

        self.out_dir_edit = QLineEdit()
        self.out_dir_edit.setPlaceholderText("فارغ للحفظ بجوار الملف الأصلي")
        self.out_dir_edit.setAccessibleDescription(
            "إن تُرك فارغاً أنشأ ورقة مجلداً باسم الكتاب بجوار أول ملف."
        )
        self.out_dir_browse_btn = _make_button("استعراض…")
        _add_browse_row(
            form, "مجلد الإخراج:", self.out_dir_edit, self.out_dir_browse_btn
        )
        root.addLayout(form)

        actions_row = QHBoxLayout()
        self.book_start_btn = _make_button("بدء التحويل")
        self.book_stop_btn = _make_button("إيقاف")
        self.book_stop_btn.setEnabled(False)
        actions_row.addWidget(self.book_start_btn)
        actions_row.addWidget(self.book_stop_btn)
        root.addLayout(actions_row)

        self.book_status_label = QLabel("الحالة: جاهز.")
        self.book_status_label.setAccessibleName("حالة تحويل الكتاب")
        self.book_status_label.setWordWrap(True)
        root.addWidget(self.book_status_label)
        root.addStretch(1)
        return tab

    def _build_line_tab(self) -> QWidget:
        tab = QWidget()
        root = QVBoxLayout(tab)

        self.line_files_list = FileDropListWidget(IMAGE_SUFFIXES, "قائمة صور الأسطر")
        self.line_add_btn = _make_button("إضافة صور…")
        self.line_remove_btn = _make_button(
            "حذف المحدد", "حذف الصور المحددة من قائمة الأسطر"
        )
        self.line_clear_btn = _make_button("مسح", "مسح قائمة صور الأسطر")
        root.addWidget(
            _create_buddy_label("صور الأسطر المنفردة:", self.line_files_list)
        )
        root.addWidget(self.line_files_list, stretch=1)
        files_bar = QHBoxLayout()
        files_bar.addWidget(self.line_add_btn)
        files_bar.addWidget(self.line_remove_btn)
        files_bar.addWidget(self.line_clear_btn)
        root.addLayout(files_bar)

        actions_row = QHBoxLayout()
        self.line_start_btn = _make_button("قراءة النص")
        self.line_stop_btn = _make_button("إيقاف", "إيقاف قراءة الأسطر")
        self.line_stop_btn.setEnabled(False)
        actions_row.addWidget(self.line_start_btn)
        actions_row.addWidget(self.line_stop_btn)
        root.addLayout(actions_row)

        self.line_status_label = QLabel("الحالة: جاهز.")
        self.line_status_label.setAccessibleName("حالة قراءة الأسطر")
        self.line_status_label.setWordWrap(True)
        root.addWidget(self.line_status_label)
        root.addStretch(1)
        return tab

    def _build_result_tab(self) -> QWidget:
        tab = QWidget()
        root = QVBoxLayout(tab)

        self.result_summary_label = QLabel(
            "لا توجد نتيجة بعد. ابدأ تحويلاً من تبويب «تحويل كتاب» أو «قراءة سطر»."
        )
        self.result_summary_label.setAccessibleName("ملخص النتيجة")
        self.result_summary_label.setWordWrap(True)
        root.addWidget(self.result_summary_label)

        perf_group = QGroupBox("تقرير الأداء")
        perf_layout = QVBoxLayout(perf_group)
        self.perf_report_view = QPlainTextEdit()
        self.perf_report_view.setReadOnly(True)
        self.perf_report_view.setTabChangesFocus(True)
        self.perf_report_view.setMaximumHeight(130)
        self.perf_report_view.setAccessibleName("تقرير الأداء")
        perf_layout.addWidget(self.perf_report_view)
        root.addWidget(perf_group)

        self.book_result_group = QGroupBox("الملفات الناتجة")
        book_res_layout = QVBoxLayout(self.book_result_group)
        self.outputs_list = QListWidget()
        self.outputs_list.setAccessibleName("الملفات الناتجة")
        book_res_layout.addWidget(self.outputs_list, stretch=1)
        outputs_bar = QHBoxLayout()
        self.output_open_file_btn = _make_button("فتح الملف")
        self.output_open_folder_btn = _make_button("فتح المجلد", "فتح مجلد الإخراج")
        self.output_copy_path_btn = _make_button("نسخ المسار")
        outputs_bar.addWidget(self.output_open_file_btn)
        outputs_bar.addWidget(self.output_open_folder_btn)
        outputs_bar.addWidget(self.output_copy_path_btn)
        book_res_layout.addLayout(outputs_bar)
        root.addWidget(self.book_result_group, stretch=1)

        self.line_result_group = QGroupBox("النص المستخرج")
        line_res_layout = QVBoxLayout(self.line_result_group)
        self.line_result_view = QPlainTextEdit()
        self.line_result_view.setReadOnly(True)
        self.line_result_view.setTabChangesFocus(True)
        self.line_result_view.setAccessibleName("النص المستخرج من صور الأسطر")
        line_res_layout.addWidget(self.line_result_view, stretch=1)
        line_bar = QHBoxLayout()
        self.line_copy_btn = _make_button("نسخ النتيجة")
        self.line_save_btn = _make_button("حفظ النتيجة…")
        line_bar.addWidget(self.line_copy_btn)
        line_bar.addWidget(self.line_save_btn)
        line_res_layout.addLayout(line_bar)
        self.line_result_group.setVisible(False)
        root.addWidget(self.line_result_group, stretch=1)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setTabChangesFocus(True)
        self.log_view.setMaximumBlockCount(1000)
        self.log_view.setMaximumHeight(110)
        self.log_view.setAccessibleName("سجل التشغيل التفصيلي")
        root.addWidget(_create_buddy_label("سجل التشغيل:", self.log_view))
        root.addWidget(self.log_view)
        return tab

    def _build_defaults_group(self) -> QGroupBox:
        group = QGroupBox("إعدادات التحويل الافتراضية")
        layout = QVBoxLayout(group)
        form = QFormLayout()

        self.version_combo = QComboBox()
        self.version_combo.addItems(AVAILABLE_VERSIONS)
        self.version_combo.setAccessibleDescription(
            "v1 هو الافتراضي المنزَّل؛ "
            "v1-int8 أصغر حجماً وقد يحتاج تنزيلاً عند أول استخدام."
        )
        _add_form_field(form, "إصدار نموذج القارئ (--version):", self.version_combo)

        self.workers_spin = QSpinBox()
        self.workers_spin.setRange(1, recommended_max_workers())
        self.workers_spin.setValue(DEFAULT_WORKERS)
        self.workers_spin.setAccessibleDescription(
            "عدد عمليات المعالجة المتوازية؛ الافتراضي 4 وفق توصية ورقة."
        )
        _add_form_field(form, "عدد العمليات (--workers):", self.workers_spin)

        self.page_sep_edit = QLineEdit()
        self.page_sep_edit.setPlaceholderText("اتركه فارغاً لتعطيل الفاصل في book.txt")
        self.page_sep_edit.setAccessibleDescription(
            "يدعم {page} و{printed_page}؛ إفراغه يعطّل الفاصل في book.txt."
        )
        _add_form_field(form, "فاصل الصفحات (--page-separator):", self.page_sep_edit)
        layout.addLayout(form)

        self.page_breaks_chk = QCheckBox("فواصل صفحات صارمة (--page-breaks)")
        self.page_breaks_chk.setAccessibleName("إبقاء فواصل الصفحات الصارمة")
        self.no_english_chk = QCheckBox("تعطيل القارئ الإنجليزي (--no-english)")
        self.no_english_chk.setAccessibleName("تعطيل القارئ الإنجليزي الثانوي")
        self.no_crop_chk = QCheckBox("تعطيل القص التلقائي للأسطر (--no-crop)")
        self.no_crop_chk.setAccessibleName("تعطيل القص التلقائي لهوامش الأسطر")
        self.no_split_chk = QCheckBox("تعطيل تقسيم الأسطر (--no-split)")
        self.no_split_chk.setAccessibleName("تعطيل تقسيم الصورة إلى أسطر")
        self.sound_muted_chk = QCheckBox("كتم التنبيه الصوتي عند انتهاء العملية")
        self.sound_muted_chk.setAccessibleName("كتم التنبيه الصوتي عند انتهاء العملية")
        self.auto_update_chk = QCheckBox("التحقق التلقائي من التحديثات عند فتح التطبيق")
        self.auto_update_chk.setAccessibleName(
            "التحقق التلقائي من التحديثات عند فتح التطبيق"
        )

        for checkbox in (
            self.page_breaks_chk,
            self.no_english_chk,
            self.no_crop_chk,
            self.no_split_chk,
            self.sound_muted_chk,
            self.auto_update_chk,
        ):
            layout.addWidget(checkbox)
        return group

    def _build_models_group(self) -> QGroupBox:
        group = QGroupBox("النماذج والمسارات والوسيطات")
        form = QFormLayout(group)

        self.exe_edit = QLineEdit()
        self.exe_edit.setPlaceholderText("اتركه فارغاً للاكتشاف التلقائي")
        self.exe_browse_btn = _make_button("استعراض…")
        _add_browse_row(form, "مسار waraqa.exe:", self.exe_edit, self.exe_browse_btn)

        self.detected_exe_label = QLabel("")
        self.detected_exe_label.setAccessibleName("مسار waraqa المكتشف تلقائياً")
        self.detected_exe_label.setWordWrap(True)
        form.addRow(QLabel("المسار المكتشف:"), self.detected_exe_label)

        self.model_edit = QLineEdit()
        self.model_browse_btn = _make_button("استعراض…")
        _add_browse_row(
            form, "نموذج القارئ (--model):", self.model_edit, self.model_browse_btn
        )

        self.layout_model_edit = QLineEdit()
        self.layout_model_browse_btn = _make_button("استعراض…")
        _add_browse_row(
            form,
            "نموذج التخطيط (--layout-model):",
            self.layout_model_edit,
            self.layout_model_browse_btn,
        )

        self.model_dir_edit = QLineEdit()
        self.model_dir_browse_btn = _make_button("استعراض…")
        _add_browse_row(
            form,
            "مجلد النماذج (--model-dir):",
            self.model_dir_edit,
            self.model_dir_browse_btn,
        )

        self.hub_repo_edit = QLineEdit()
        self.hub_repo_edit.setPlaceholderText(
            "اختياري — الافتراضي ieasybooks-org/waraqa"
        )
        _add_form_field(form, "مستودع النماذج (WARAQA_HUB_REPO):", self.hub_repo_edit)

        self.extra_args_edit = QLineEdit()
        self.extra_args_edit.setPlaceholderText(
            "مثال: --flag value لتمرير خيارات جديدة فوراً"
        )
        _add_form_field(form, "وسيطات إضافية:", self.extra_args_edit)
        return group

    def _build_compat_group(self) -> QGroupBox:
        group = QGroupBox("توافق خيارات waraqa (--help)")
        layout = QVBoxLayout(group)
        self.help_status_view = QPlainTextEdit()
        self.help_status_view.setReadOnly(True)
        self.help_status_view.setTabChangesFocus(True)
        self.help_status_view.setMaximumHeight(85)
        self.help_status_view.setAccessibleName("تقرير توافق خيارات waraqa")
        self.help_status_view.setPlainText("جارٍ التحقق من خيارات waraqa…")
        self.help_recheck_btn = _make_button("إعادة فحص توافق waraqa")
        self.check_update_btn = _make_button(
            f"التحقق من وجود تحديثات (الحالي v{APP_VERSION})",
            "التحقق من وجود تحديثات للتطبيق",
        )
        layout.addWidget(self.help_status_view)
        layout.addWidget(self.help_recheck_btn)
        layout.addWidget(self.check_update_btn)
        return group

    def _build_settings_tab(self) -> QWidget:
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.addWidget(self._build_defaults_group())
        layout.addWidget(self._build_models_group())
        layout.addWidget(self._build_compat_group())
        self.save_settings_btn = _make_button("حفظ الإعدادات")
        layout.addWidget(self.save_settings_btn)
        layout.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        return scroll

    def _configure_tab_order(self) -> None:
        book_order: list[QWidget] = [
            self.book_files_list,
            self.book_add_btn,
            self.book_remove_btn,
            self.book_clear_btn,
            self.pages_edit,
            self.title_edit,
            self.out_dir_edit,
            self.out_dir_browse_btn,
            self.book_start_btn,
            self.book_stop_btn,
        ]
        line_order: list[QWidget] = [
            self.line_files_list,
            self.line_add_btn,
            self.line_remove_btn,
            self.line_clear_btn,
            self.line_start_btn,
            self.line_stop_btn,
        ]
        result_order: list[QWidget] = [
            self.perf_report_view,
            self.outputs_list,
            self.output_open_file_btn,
            self.output_open_folder_btn,
            self.output_copy_path_btn,
            self.line_result_view,
            self.line_copy_btn,
            self.line_save_btn,
            self.log_view,
        ]
        settings_order: list[QWidget] = [
            self.version_combo,
            self.workers_spin,
            self.page_sep_edit,
            self.page_breaks_chk,
            self.no_english_chk,
            self.no_crop_chk,
            self.no_split_chk,
            self.sound_muted_chk,
            self.auto_update_chk,
            self.exe_edit,
            self.exe_browse_btn,
            self.model_edit,
            self.model_browse_btn,
            self.layout_model_edit,
            self.layout_model_browse_btn,
            self.model_dir_edit,
            self.model_dir_browse_btn,
            self.hub_repo_edit,
            self.extra_args_edit,
            self.help_status_view,
            self.help_recheck_btn,
            self.check_update_btn,
            self.save_settings_btn,
        ]
        for chain in (book_order, line_order, result_order, settings_order):
            for first, second in zip(chain, chain[1:]):
                self.setTabOrder(first, second)

    def _connect_signals(self) -> None:
        self.book_add_btn.clicked.connect(self._browse_book_files)
        self.book_remove_btn.clicked.connect(self.book_files_list.remove_selected)
        self.book_clear_btn.clicked.connect(self.book_files_list.clear_all)
        self.book_files_list.drop_rejected.connect(self.book_status_label.setText)
        self.out_dir_browse_btn.clicked.connect(self._browse_out_dir)
        self.book_start_btn.clicked.connect(self._start_book_job)
        self.book_stop_btn.clicked.connect(self._stop_current_job)
        self.outputs_list.itemSelectionChanged.connect(
            self._update_output_action_buttons
        )
        self.outputs_list.itemActivated.connect(lambda _: self._open_selected_output())
        self.output_open_file_btn.clicked.connect(self._open_selected_output)
        self.output_open_folder_btn.clicked.connect(self._open_output_folder)
        self.output_copy_path_btn.clicked.connect(self._copy_selected_output_path)

        self.line_add_btn.clicked.connect(self._browse_line_files)
        self.line_remove_btn.clicked.connect(self.line_files_list.remove_selected)
        self.line_clear_btn.clicked.connect(self.line_files_list.clear_all)
        self.line_files_list.drop_rejected.connect(self.line_status_label.setText)
        self.line_start_btn.clicked.connect(self._start_line_job)
        self.line_stop_btn.clicked.connect(self._stop_current_job)
        self.line_copy_btn.clicked.connect(self._copy_line_result)
        self.line_save_btn.clicked.connect(self._save_line_result)
        self.line_result_view.textChanged.connect(self._update_line_action_buttons)

        self.exe_browse_btn.clicked.connect(self._browse_exe)
        self.model_browse_btn.clicked.connect(
            lambda: self._browse_onnx_file(self.model_edit, "اختر نموذج القارئ")
        )
        self.layout_model_browse_btn.clicked.connect(
            lambda: self._browse_onnx_file(self.layout_model_edit, "اختر نموذج التخطيط")
        )
        self.model_dir_browse_btn.clicked.connect(self._browse_model_dir)
        self.help_recheck_btn.clicked.connect(self.run_help_check)
        self.check_update_btn.clicked.connect(
            lambda: self.start_update_check(manual=True)
        )
        self.save_settings_btn.clicked.connect(self._save_all_settings)
        self._update_check_done.connect(self._on_update_check_done)
        self._update_progress.connect(self._on_update_progress)
        self._update_download_done.connect(self._on_update_download_done)

        self._job_process.readyReadStandardError.connect(self._read_job_stderr)
        self._job_process.readyReadStandardOutput.connect(self._read_job_stdout)
        self._job_process.finished.connect(self._on_job_finished)
        self._job_process.errorOccurred.connect(self._on_job_error)

        self._help_process.readyReadStandardOutput.connect(
            lambda: setattr(
                self,
                "_help_stdout",
                self._help_stdout
                + _decode_bytes(self._help_process.readAllStandardOutput()),
            )
        )
        self._help_process.readyReadStandardError.connect(
            lambda: setattr(
                self,
                "_help_stderr",
                self._help_stderr
                + _decode_bytes(self._help_process.readAllStandardError()),
            )
        )
        self._help_process.finished.connect(self._on_help_finished)
        self._help_process.errorOccurred.connect(self._on_help_error)

    def start_update_check(self, manual: bool) -> None:
        if self._update_checking or self._update_downloading:
            return
        self._update_checking = True
        if manual:
            self.check_update_btn.setEnabled(False)

        def _worker() -> None:
            try:
                info = check_latest_release(APP_VERSION)
                self._update_check_done.emit(info, "", manual)
            except UpdateError as exc:
                self._update_check_done.emit(None, str(exc), manual)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_update_check_done(self, info: object, error_msg: str, manual: bool) -> None:
        self._update_checking = False
        self.check_update_btn.setEnabled(True)
        if error_msg:
            if manual:
                QMessageBox.warning(self, "تعذّر فحص التحديثات", error_msg)
            return
        if not isinstance(info, ReleaseInfo):
            if manual:
                QMessageBox.information(
                    self,
                    "لا توجد تحديثات",
                    f"أنت تستخدم أحدث إصدار حالياً (v{APP_VERSION}).",
                )
            return
        self._prompt_update(info)

    def _prompt_update(self, info: ReleaseInfo) -> None:
        size_mb = info.size_bytes / (1024 * 1024) if info.size_bytes else 0.0
        size_line = f"\nالحجم: {size_mb:.1f} MB" if size_mb > 0 else ""
        dialog = QMessageBox(self)
        dialog.setWindowTitle("تحديث متاح")
        dialog.setIcon(QMessageBox.Icon.Information)
        dialog.setText(
            f"يتوفر إصدار جديد: v{info.version} (الحالي: v{APP_VERSION}).{size_line}"
        )
        if info.notes:
            dialog.setInformativeText(info.notes[:600])
        is_frozen = bool(getattr(sys, "frozen", False))
        install_btn = (
            dialog.addButton("تنزيل وتثبيت الآن", QMessageBox.ButtonRole.AcceptRole)
            if is_frozen
            else None
        )
        open_btn = dialog.addButton(
            "فتح صفحة الإصدار", QMessageBox.ButtonRole.ActionRole
        )
        later_btn = dialog.addButton("لاحقاً", QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(install_btn or open_btn)
        dialog.exec()
        clicked = dialog.clickedButton()
        if clicked is install_btn and install_btn is not None:
            self._start_update_download(info)
        elif clicked is open_btn:
            QDesktopServices.openUrl(QUrl(info.html_url))
        elif clicked is later_btn:
            return

    def _start_update_download(self, info: ReleaseInfo) -> None:
        if self._job_process.state() != QProcess.ProcessState.NotRunning:
            QMessageBox.warning(
                self,
                "عملية قيد التشغيل",
                "أوقف عملية التحويل الحالية أو انتظر اكتمالها قبل تثبيت التحديث.",
            )
            return
        if not is_dir_writable(APP_DIR):
            QMessageBox.warning(
                self,
                "تعذّرت الكتابة",
                "مجلد التطبيق محمي من الكتابة؛ سُتفتح صفحة الإصدار للتحديث اليدوي.",
            )
            QDesktopServices.openUrl(QUrl(info.html_url))
            return
        self._update_downloading = True
        self._update_cancel_event = threading.Event()
        self._last_update_pct = -1
        progress = QProgressDialog(
            f"جارٍ تحميل التحديث v{info.version}…", "إلغاء", 0, 100, self
        )
        progress.setWindowTitle("تحديث ورقة")
        progress.setAccessibleName("تقدم تحميل التحديث")
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        progress.canceled.connect(self._update_cancel_event.set)
        progress.show()
        self._update_dialog = progress

        dest_dir = Path(tempfile.mkdtemp(prefix="waraqa-update-"))

        def _worker() -> None:
            try:
                zip_path = download_and_verify_release(
                    info,
                    dest_dir=dest_dir,
                    progress_cb=lambda done, total: self._update_progress.emit(
                        done, total
                    ),
                    cancel_event=self._update_cancel_event,
                )
                self._update_download_done.emit(info, zip_path, "")
            except UpdateError as exc:
                self._update_download_done.emit(info, None, str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_update_progress(self, downloaded: int, total: int) -> None:
        if self._update_dialog is None or total <= 0:
            return
        pct = min(100, int((downloaded * 100) / total))
        if pct == self._last_update_pct or (
            pct - self._last_update_pct < 2 and pct < 100
        ):
            return
        self._last_update_pct = pct
        self._update_dialog.setValue(pct)
        done_mb = downloaded / (1024 * 1024)
        total_mb = total / (1024 * 1024)
        self._update_dialog.setLabelText(
            f"جارٍ تحميل التحديث: {done_mb:.1f} من {total_mb:.1f} MB ({pct}%)"
        )

    def _on_update_download_done(
        self, info: object, zip_path: object, error_msg: str
    ) -> None:
        self._update_downloading = False
        if self._update_dialog is not None:
            self._update_dialog.close()
            self._update_dialog.deleteLater()
            self._update_dialog = None
        if error_msg or not isinstance(zip_path, Path):
            if error_msg and "أُلغي" not in error_msg:
                QMessageBox.warning(self, "تعذّر التحديث", error_msg)
            return
        try:
            launch_update_script(
                zip_path=zip_path,
                app_dir=APP_DIR,
                exe_path=Path(sys.executable).resolve(),
            )
        except UpdateError as exc:
            QMessageBox.warning(self, "تعذّر التحديث", str(exc))
            return
        if isinstance(info, ReleaseInfo):
            self.close()

    def _register_shortcuts(self) -> None:
        for key_seq in ("Ctrl+Return", "Ctrl+Enter"):
            shortcut = QShortcut(QKeySequence(key_seq), self)
            shortcut.activated.connect(self._trigger_active_tab_run)
        save_action = QAction(self)
        save_action.setShortcut(QKeySequence("Ctrl+S"))
        save_action.triggered.connect(self._save_all_settings_from_shortcut)
        self.addAction(save_action)

    def _apply_settings_to_ui(self, settings: AppSettings) -> None:
        self.workers_spin.setValue(settings.workers)
        idx = self.version_combo.findText(settings.version)
        self.version_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.page_breaks_chk.setChecked(settings.page_breaks)
        self.no_english_chk.setChecked(settings.no_english)
        self.no_crop_chk.setChecked(settings.no_crop)
        self.no_split_chk.setChecked(settings.no_split)
        self.exe_edit.setText(settings.waraqa_exe)
        self.model_edit.setText(settings.model_path)
        self.layout_model_edit.setText(settings.layout_model_path)
        self.model_dir_edit.setText(settings.model_dir)
        self.page_sep_edit.setText(settings.page_separator)
        self.hub_repo_edit.setText(settings.hub_repo)
        self.extra_args_edit.setText(settings.extra_args)
        self.sound_muted_chk.setChecked(settings.sound_muted)
        self.auto_update_chk.setChecked(settings.auto_update)

    def _collect_settings(self) -> AppSettings:
        return AppSettings(
            waraqa_exe=self.exe_edit.text(),
            version=self.version_combo.currentText() or DEFAULT_VERSION,
            workers=self.workers_spin.value(),
            page_breaks=self.page_breaks_chk.isChecked(),
            no_english=self.no_english_chk.isChecked(),
            page_images=False,
            page_separator=self.page_sep_edit.text(),
            no_crop=self.no_crop_chk.isChecked(),
            no_split=self.no_split_chk.isChecked(),
            model_path=self.model_edit.text(),
            layout_model_path=self.layout_model_edit.text(),
            model_dir=self.model_dir_edit.text(),
            hub_repo=self.hub_repo_edit.text(),
            extra_args=self.extra_args_edit.text(),
            sound_muted=self.sound_muted_chk.isChecked(),
            auto_update=self.auto_update_chk.isChecked(),
            last_input_dir=self._settings.last_input_dir,
            last_output_dir=self._settings.last_output_dir,
        )

    def _update_detected_exe_label(self) -> None:
        resolved = resolve_waraqa_exe(self.exe_edit.text(), base_dir=APP_DIR)
        if resolved:
            self.detected_exe_label.setText(str(resolved))
        else:
            self.detected_exe_label.setText(
                "غير موجود — يرجى تحديد مسار waraqa.exe يدوياً."
            )

    def _remember_input_dir(self, file_path: str) -> None:
        self._settings.last_input_dir = str(Path(file_path).parent)
        save_last_dirs(
            CONFIG_PATH, self._settings.last_input_dir, self._settings.last_output_dir
        )

    def _remember_output_dir(self, dir_path: str) -> None:
        self._settings.last_output_dir = dir_path
        save_last_dirs(
            CONFIG_PATH, self._settings.last_input_dir, self._settings.last_output_dir
        )

    def _browse_book_files(self) -> None:
        start_dir = self._settings.last_input_dir or str(Path.home())
        selected, _ = QFileDialog.getOpenFileNames(
            self, "اختر ملف PDF أو صور صفحات", start_dir, BOOK_FILE_FILTER
        )
        if selected:
            self.book_files_list.add_paths(selected)
            self._remember_input_dir(selected[0])

    def _browse_line_files(self) -> None:
        start_dir = self._settings.last_input_dir or str(Path.home())
        selected, _ = QFileDialog.getOpenFileNames(
            self, "اختر صور الأسطر", start_dir, IMAGE_FILE_FILTER
        )
        if selected:
            self.line_files_list.add_paths(selected)
            self._remember_input_dir(selected[0])

    def _browse_out_dir(self) -> None:
        start_dir = (
            self.out_dir_edit.text().strip()
            or self._settings.last_output_dir
            or str(Path.home())
        )
        folder = QFileDialog.getExistingDirectory(self, "اختر مجلد الإخراج", start_dir)
        if folder:
            self.out_dir_edit.setText(folder)
            self._remember_output_dir(folder)

    def _browse_exe(self) -> None:
        start_dir = (
            str(Path(self.exe_edit.text()).parent)
            if self.exe_edit.text().strip()
            else str(APP_DIR)
        )
        selected, _ = QFileDialog.getOpenFileName(
            self,
            "اختر ملف waraqa.exe",
            start_dir,
            "ملفات تنفيذية (*.exe);;كل الملفات (*)",
        )
        if selected:
            self.exe_edit.setText(selected)
            self._update_detected_exe_label()

    def _browse_onnx_file(self, target: QLineEdit, dialog_title: str) -> None:
        start_dir = (
            str(Path(target.text()).parent)
            if target.text().strip()
            else str(Path.home())
        )
        selected, _ = QFileDialog.getOpenFileName(
            self, dialog_title, start_dir, ONNX_FILE_FILTER
        )
        if selected:
            target.setText(selected)

    def _browse_model_dir(self) -> None:
        start_dir = self.model_dir_edit.text().strip() or str(Path.home())
        folder = QFileDialog.getExistingDirectory(self, "اختر مجلد النماذج", start_dir)
        if folder:
            self.model_dir_edit.setText(folder)

    def _save_all_settings_from_shortcut(self) -> None:
        if self.tabs.currentWidget() is self._settings_tab:
            self._save_all_settings()

    def _save_all_settings(self) -> None:
        previous_exe = self._settings.waraqa_exe
        settings = self._collect_settings()
        try:
            save_settings(CONFIG_PATH, settings)
        except OSError as exc:
            QMessageBox.warning(self, "تعذّر الحفظ", f"تعذّر حفظ الإعدادات:\n{exc}")
            return
        self._settings = settings
        self._update_detected_exe_label()
        if clean_text(settings.waraqa_exe) != clean_text(previous_exe):
            self.run_help_check()
        QMessageBox.information(
            self, "تم الحفظ", "حُفظت الإعدادات في config.ini بنجاح."
        )

    def _trigger_active_tab_run(self) -> None:
        current = self.tabs.currentWidget()
        if current is self._book_tab:
            self._start_book_job()
        elif current is self._line_tab:
            self._start_line_job()

    def _set_running_state(self, running: bool, mode: str) -> None:
        self.book_start_btn.setEnabled(not running)
        self.line_start_btn.setEnabled(not running)
        self.book_stop_btn.setEnabled(running and mode == "book")
        self.line_stop_btn.setEnabled(running and mode == "line")

    def _resolve_exe_or_warn(self) -> Path | None:
        exe_path = resolve_waraqa_exe(self.exe_edit.text(), base_dir=APP_DIR)
        if exe_path:
            return exe_path
        QMessageBox.warning(
            self,
            "waraqa غير موجود",
            "تعذّر العثور على waraqa.exe. حدّد مساره في تبويب «الإعدادات».",
        )
        return None

    def _start_book_job(self) -> None:
        if self._job_process.state() != QProcess.ProcessState.NotRunning:
            return
        exe_path = self._resolve_exe_or_warn()
        if not exe_path:
            return
        book_paths = self.book_files_list.paths()
        settings = self._collect_settings()
        has_pdf = any(
            Path(entry).suffix.lower() in PDF_SUFFIXES for entry in book_paths
        )
        settings.page_images = bool(book_paths) and not has_pdf
        request = BookJobRequest(
            inputs=book_paths,
            out_dir=self.out_dir_edit.text(),
            pages=self.pages_edit.text(),
            title=self.title_edit.text(),
            settings=settings,
        )
        try:
            cmd = build_book_command(exe_path, request)
        except ValueError as exc:
            QMessageBox.warning(self, "تحقق من المدخلات", str(exc))
            return

        self.outputs_list.clear()
        self.log_view.clear()
        self.perf_report_view.clear()
        self.book_result_group.setVisible(True)
        self.line_result_group.setVisible(False)
        self.result_summary_label.setText("جارٍ تحويل الكتاب…")
        self._current_out_dir = resolve_effective_output_dir(
            request.inputs, request.out_dir
        )
        self._update_output_action_buttons()
        self.book_status_label.setText("الحالة: جارٍ بدء التحويل…")
        self._launch_job(cmd, Path(request.inputs[0]).parent, "book", settings)

    def _start_line_job(self) -> None:
        if self._job_process.state() != QProcess.ProcessState.NotRunning:
            return
        exe_path = self._resolve_exe_or_warn()
        if not exe_path:
            return
        settings = self._collect_settings()
        request = LineJobRequest(inputs=self.line_files_list.paths(), settings=settings)
        try:
            cmd = build_line_command(exe_path, request)
        except ValueError as exc:
            QMessageBox.warning(self, "تحقق من المدخلات", str(exc))
            return

        self.line_result_view.clear()
        self.log_view.clear()
        self.perf_report_view.clear()
        self.book_result_group.setVisible(False)
        self.line_result_group.setVisible(True)
        self.result_summary_label.setText("جارٍ قراءة صور الأسطر…")
        self.line_status_label.setText("الحالة: جارٍ قراءة صور الأسطر…")
        self._launch_job(cmd, Path(request.inputs[0]).parent, "line", settings)

    def _launch_job(
        self, cmd: list[str], cwd: Path, mode: str, settings: AppSettings
    ) -> None:
        self._active_mode = mode
        self._user_stopped = False
        self._stdout_buf = ""
        self._stderr_buf = ""
        self._stdout_full = ""
        self._stderr_full = ""
        self._current_cwd = cwd
        self._run_started_at = time.monotonic()
        self._run_version = clean_text(settings.version) or DEFAULT_VERSION
        self._run_workers = settings.workers
        self._pages_seen = 0
        self._run_items_count = (
            self.line_files_list.count()
            if mode == "line"
            else self.book_files_list.count()
        )
        _apply_process_env(self._job_process, settings.hub_repo)
        self._job_process.setWorkingDirectory(str(cwd))
        self._set_running_state(True, mode)
        self._job_process.start(cmd[0], cmd[1:])

    def _stop_current_job(self) -> None:
        if self._job_process.state() == QProcess.ProcessState.NotRunning:
            return
        self._user_stopped = True
        self._active_status_label().setText("الحالة: جارٍ إيقاف العملية…")
        terminate_process_tree(self._job_process)

    def _read_job_stderr(self) -> None:
        chunk = _decode_bytes(self._job_process.readAllStandardError())
        self._stderr_full += chunk
        lines, self._stderr_buf = split_stream_chunks(self._stderr_buf, chunk)
        for line in lines:
            self._append_stderr_line(line)

    def _append_stderr_line(self, line: str) -> None:
        page_num = extract_page_number(line)
        if page_num is not None:
            self._pages_seen = max(self._pages_seen, page_num)
        progress_msg = parse_progress_line(line)
        if progress_msg and self._active_mode == "book":
            self.book_status_label.setText(f"الحالة: {progress_msg}")
            self.log_view.appendPlainText(progress_msg)
        else:
            self.log_view.appendPlainText(line)

    def _read_job_stdout(self) -> None:
        chunk = _decode_bytes(self._job_process.readAllStandardOutput())
        self._stdout_full += chunk
        _, self._stdout_buf = split_stream_chunks(self._stdout_buf, chunk)

    def _on_job_error(self, _error: QProcess.ProcessError) -> None:
        if self._job_process.state() != QProcess.ProcessState.NotRunning:
            return
        self._set_running_state(False, self._active_mode)
        if not self._user_stopped:
            msg = f"تعذّر تشغيل waraqa: {self._job_process.errorString()}"
            self._active_status_label().setText(f"الحالة: {msg}")
            play_alert_sound("error", self.sound_muted_chk.isChecked())

    def _active_status_label(self) -> QLabel:
        if self._active_mode == "book":
            return self.book_status_label
        return self.line_status_label

    def _write_perf_report(self, outcome: str, artifacts: Sequence[Path] = ()) -> None:
        elapsed = max(0.0, time.monotonic() - self._run_started_at)
        total_bytes = sum(p.stat().st_size for p in artifacts if p.is_file())
        metrics = JobMetrics(
            mode=self._active_mode,
            outcome=outcome,
            elapsed_seconds=elapsed,
            version=self._run_version,
            workers=self._run_workers,
            pages_processed=self._pages_seen,
            files_count=len(artifacts),
            total_output_bytes=total_bytes,
            items_count=self._run_items_count,
        )
        self.perf_report_view.setPlainText(format_performance_report(metrics))

    def _on_job_finished(
        self, exit_code: int, exit_status: QProcess.ExitStatus
    ) -> None:
        if self._stderr_buf.strip():
            self._append_stderr_line(self._stderr_buf.strip())
            self._stderr_buf = ""
        self._set_running_state(False, self._active_mode)

        if self._user_stopped:
            self._active_status_label().setText("الحالة: أُوقِفت العملية.")
            self.result_summary_label.setText("أُوقِفت العملية قبل الاكتمال.")
            self._write_perf_report("أُوقفت يدوياً")
            return
        if exit_status == QProcess.ExitStatus.NormalExit and exit_code == 0:
            self._finish_success()
            self.tabs.setCurrentWidget(self._result_tab)
            play_alert_sound("success", self.sound_muted_chk.isChecked())
            return
        self._finish_failure(exit_code)
        self.tabs.setCurrentWidget(self._result_tab)
        play_alert_sound("error", self.sound_muted_chk.isChecked())

    def _finish_success(self) -> None:
        if self._active_mode == "book":
            artifacts = parse_output_paths(
                self._stdout_full,
                effective_out_dir=self._current_out_dir,
                cwd=self._current_cwd,
            )
            self.outputs_list.clear()
            for artifact in artifacts:
                item = QListWidgetItem(f"{artifact.name} — {artifact}")
                item.setData(Qt.ItemDataRole.UserRole, str(artifact))
                self.outputs_list.addItem(item)
            self.book_result_group.setVisible(True)
            self.line_result_group.setVisible(False)
            self._update_output_action_buttons()
            summary = f"اكتمل التحويل. عدد الملفات الناتجة: {len(artifacts)}."
            self.result_summary_label.setText(summary)
            self.book_status_label.setText(f"الحالة: {summary} عُرضت في تبويب Result.")
            self._write_perf_report("اكتمل بنجاح", artifacts)
            return

        self.line_result_view.setPlainText(self._stdout_full.strip())
        self.book_result_group.setVisible(False)
        self.line_result_group.setVisible(True)
        summary = "اكتملت قراءة صور الأسطر."
        self.result_summary_label.setText(summary)
        self.line_status_label.setText(f"الحالة: {summary} عُرضت في تبويب Result.")
        self._write_perf_report("اكتمل بنجاح")

    def _finish_failure(self, exit_code: int) -> None:
        hint = detect_offline_model_hint(self._stderr_full)
        stderr_lines = [
            line.strip() for line in self._stderr_full.splitlines() if line.strip()
        ]
        tail = stderr_lines[-1] if stderr_lines else f"رمز الخروج {exit_code}"
        summary = f"فشلت العملية: {tail}"
        if hint:
            summary = f"{summary}\n{hint}"
            self.log_view.appendPlainText(hint)
        self.result_summary_label.setText(summary)
        self._active_status_label().setText(f"الحالة: {summary}")
        self._write_perf_report(f"فشل (رمز الخروج {exit_code})")

    def run_help_check(self) -> None:
        if self._help_process.state() != QProcess.ProcessState.NotRunning:
            return
        exe_path = resolve_waraqa_exe(self.exe_edit.text(), base_dir=APP_DIR)
        if not exe_path:
            self.help_status_view.setPlainText(
                "تعذّر الفحص لأن مسار waraqa.exe غير موجود. حدّده أعلاه ثم أعد الفحص."
            )
            return
        self._help_stdout = ""
        self._help_stderr = ""
        self.help_recheck_btn.setEnabled(False)
        self.help_status_view.setPlainText("جارٍ التحقق من خيارات waraqa…")
        _apply_process_env(self._help_process, self.hub_repo_edit.text())
        self._help_process.start(str(exe_path), ["--help"])

    def _on_help_finished(
        self, exit_code: int, exit_status: QProcess.ExitStatus
    ) -> None:
        self.help_recheck_btn.setEnabled(True)
        if exit_status != QProcess.ExitStatus.NormalExit or exit_code != 0:
            detail = self._help_stderr.strip() or f"رمز الخروج {exit_code}"
            self.help_status_view.setPlainText(f"تعذّر قراءة waraqa --help: {detail}")
            return
        compat = diff_help_flags(parse_help_flags(self._help_stdout))
        self.help_status_view.setPlainText(format_help_report(compat))

    def _on_help_error(self, _error: QProcess.ProcessError) -> None:
        self.help_recheck_btn.setEnabled(True)
        self.help_status_view.setPlainText(
            f"تعذّر تشغيل فحص التوافق: {self._help_process.errorString()}"
        )

    def _selected_output_path(self) -> Path | None:
        selected = self.outputs_list.currentItem()
        if not selected:
            return None
        raw = selected.data(Qt.ItemDataRole.UserRole)
        return Path(raw) if raw else None

    def _update_output_action_buttons(self) -> None:
        has_selection = self._selected_output_path() is not None
        has_folder = has_selection or (
            self._current_out_dir is not None and self._current_out_dir.exists()
        )
        self.output_open_file_btn.setEnabled(has_selection)
        self.output_open_folder_btn.setEnabled(has_folder)
        self.output_copy_path_btn.setEnabled(has_selection)

    def _open_selected_output(self) -> None:
        target = self._selected_output_path()
        if target and target.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def _open_output_folder(self) -> None:
        selected = self._selected_output_path()
        folder = selected.parent if selected else self._current_out_dir
        if folder and folder.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _copy_selected_output_path(self) -> None:
        target = self._selected_output_path()
        if target:
            QApplication.clipboard().setText(str(target))
            self.result_summary_label.setText(f"نُسخ المسار: {target.name}.")

    def _update_line_action_buttons(self) -> None:
        has_text = bool(self.line_result_view.toPlainText().strip())
        self.line_copy_btn.setEnabled(has_text)
        self.line_save_btn.setEnabled(has_text)

    def _copy_line_result(self) -> None:
        text_content = self.line_result_view.toPlainText()
        if text_content:
            QApplication.clipboard().setText(text_content)
            self.result_summary_label.setText("نُسخت النتيجة إلى الحافظة.")

    def _save_line_result(self) -> None:
        text_content = self.line_result_view.toPlainText()
        if not text_content:
            return
        start_dir = self._settings.last_output_dir or str(Path.home())
        save_path, _ = QFileDialog.getSaveFileName(
            self,
            "حفظ النص المستخرج",
            str(Path(start_dir) / "lines.txt"),
            "ملفات نصية (*.txt)",
        )
        if not save_path:
            return
        try:
            Path(save_path).write_text(text_content, encoding="utf-8")
        except OSError as exc:
            QMessageBox.warning(self, "تعذّر الحفظ", f"تعذّر حفظ الملف:\n{exc}")
            return
        self._remember_output_dir(str(Path(save_path).parent))
        self.result_summary_label.setText(f"حُفظت النتيجة في {Path(save_path).name}.")

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._job_process.state() != QProcess.ProcessState.NotRunning:
            reply = QMessageBox.question(
                self,
                "عملية قيد التشغيل",
                "توجد عملية تحويل قيد التشغيل الآن. هل تريد إيقافها وإغلاق التطبيق؟",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self._user_stopped = True
            terminate_process_tree(self._job_process)
            self._job_process.waitForFinished(3000)

        if self._help_process.state() != QProcess.ProcessState.NotRunning:
            terminate_process_tree(self._help_process)
            self._help_process.waitForFinished(1000)

        save_last_dirs(
            CONFIG_PATH, self._settings.last_input_dir, self._settings.last_output_dir
        )
        event.accept()


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("Waraqa GUI")
    app.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    window = WaraqaMainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
