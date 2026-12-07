import os
import re
import io
import base64
import ctypes
from ctypes import wintypes
import asyncio
import time
import queue
import threading
import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext, filedialog
from datetime import datetime

BASE_DIR = r"C:\WarrantyAgent"
TEMP_DIR = os.path.join(BASE_DIR, "temp")
PROFILE_DIR = os.path.join(BASE_DIR, "chrome_profile")
GIGA_PROFILE_DIR = os.path.join(BASE_DIR, "giga_profile")
ENV_FILE = os.path.join(BASE_DIR, ".env")
LAST_CROP_FILE = os.path.join(TEMP_DIR, "last_crop.png")
LAST_DEFECT_FILE = os.path.join(TEMP_DIR, "last_defect.png")
ITSNN_DEBUG_FILE = os.path.join(TEMP_DIR, "itsnn_debug.txt")

os.makedirs(TEMP_DIR, exist_ok=True)
os.makedirs(PROFILE_DIR, exist_ok=True)
os.makedirs(GIGA_PROFILE_DIR, exist_ok=True)
os.environ["TMP"] = TEMP_DIR
os.environ["TEMP"] = TEMP_DIR


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi_transform(data: bytes, decrypt: bool = False) -> bytes:
    """Protect a credential with Windows DPAPI for the current Windows user."""
    if os.name != "nt":
        raise RuntimeError("Защита пароля DPAPI доступна только в Windows.")
    source_buffer = ctypes.create_string_buffer(data)
    source = _DataBlob(len(data), ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = _DataBlob()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob), wintypes.LPCWSTR, ctypes.POINTER(_DataBlob),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob), ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DataBlob), ctypes.c_void_p, ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    if decrypt:
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(source), None, None, None, None, 0, ctypes.byref(target)
        )
    else:
        ok = crypt32.CryptProtectData(
            ctypes.byref(source), "Jarvis Warranty ITSNN", None, None, None, 0,
            ctypes.byref(target)
        )
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        kernel32.LocalFree(target.pbData)


def load_env_file(path: str) -> dict[str, str]:
    data = {}
    if not os.path.exists(path):
        return data
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            data[k.strip()] = v.strip()
    secret = data.get("ITSNN_PASSWORD", "")
    if secret.startswith("dpapi:v1:"):
        encrypted = base64.b64decode(secret.removeprefix("dpapi:v1:"), validate=True)
        data["ITSNN_PASSWORD"] = _dpapi_transform(encrypted, decrypt=True).decode("utf-8")
    return data


def save_env_file(path: str, login: str, password: str):
    encrypted = base64.b64encode(_dpapi_transform(password.strip().encode("utf-8"))).decode("ascii")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp_path = path + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as f:
        f.write(f"ITSNN_LOGIN={login.strip()}\n")
        f.write(f"ITSNN_PASSWORD=dpapi:v1:{encrypted}\n")
    os.replace(temp_path, path)


import cv2
import numpy as np
import pyautogui
import pyperclip
from PIL import Image, ImageGrab
from playwright.sync_api import sync_playwright
from pywinauto import Application
import pywinauto.keyboard as keyboard

try:
    import pytesseract
    for _tess_path in [
        r"C:\WarrantyAgent\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    ]:
        if os.path.exists(_tess_path):
            pytesseract.pytesseract.tesseract_cmd = _tess_path
            break
except Exception:
    pytesseract = None

try:
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.graphics.imaging import BitmapDecoder
    from winrt.windows.storage.streams import InMemoryRandomAccessStream, DataWriter
    HAS_WINRT = True
except Exception:
    HAS_WINRT = False

try:
    from paddleocr import PaddleOCR as _PaddleOCRClass
    _PADDLE_ENGINE = None
except Exception:
    _PaddleOCRClass = None
    _PADDLE_ENGINE = None


def get_paddle_engine():
    global _PADDLE_ENGINE
    if _PaddleOCRClass is None:
        return None
    if _PADDLE_ENGINE is None:
        try:
            _PADDLE_ENGINE = _PaddleOCRClass(use_angle_cls=True, lang="ru", show_log=False)
        except Exception:
            try:
                _PADDLE_ENGINE = _PaddleOCRClass(lang="ru", show_log=False)
            except Exception:
                _PADDLE_ENGINE = False
    return _PADDLE_ENGINE if _PADDLE_ENGINE else None


KNOWN_WMIS = ["X1M", "X96", "X89", "X8U", "X8N", "Z8T", "X4X", "X9F", "X8J", "X4H"]
VIN_CHAR_MAP = {"O": "0", "Q": "0", "I": "1"}


def normalize_vin_candidate(raw: str) -> str:
    cleaned = re.sub(r"[^A-Z0-9]", "", raw.upper())
    return "".join(VIN_CHAR_MAP.get(ch, ch) for ch in cleaned)


def is_valid_vin(vin: str) -> bool:
    return bool(re.fullmatch(r"[A-HJ-NPR-Z0-9]{17}", vin))


def is_noise_vin(vin: str) -> bool:
    bad_tokens = ("ERU", "RU00", "RUR", "000000", "000001", "MASS", "000NA")
    return any(tok in vin for tok in bad_tokens)


def extract_all_vins_from_text(text: str) -> list[str]:
    if not text:
        return []
    found: list[str] = []
    upper_text = text.upper()

    for line in upper_text.splitlines():
        for token in re.split(r"[\s|/:;,*()\[\]{}.,\"'«»—–-]+", line.strip()):
            clean = normalize_vin_candidate(token)
            if is_valid_vin(clean) and not is_noise_vin(clean) and clean not in found:
                found.append(clean)

    for wmi in KNOWN_WMIS:
        for m in re.finditer(rf"\b{wmi}\s*[-–]?\s*([A-Z0-9\s-]{{14,22}})\b", upper_text):
            cand = normalize_vin_candidate(wmi + m.group(1))[:17]
            if is_valid_vin(cand) and not is_noise_vin(cand) and cand not in found:
                found.append(cand)

    return found


def extract_vin_from_text(text: str) -> str | None:
    vins = extract_all_vins_from_text(text)
    return vins[0] if vins else None


async def _win_ocr_async(png_bytes: bytes) -> str:
    engine = OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        return ""
    stream = InMemoryRandomAccessStream()
    writer = DataWriter(stream)
    writer.write_bytes(png_bytes)
    await writer.store_async()
    await writer.flush_async()
    writer.detach_stream()
    stream.seek(0)
    decoder = await BitmapDecoder.create_async(stream)
    bitmap = await decoder.get_software_bitmap_async()
    result = await engine.recognize_async(bitmap)
    return result.text or ""


def win_ocr_pil(pil_img: Image.Image) -> str:
    if not HAS_WINRT:
        return ""
    buf = io.BytesIO()
    pil_img.convert("RGB").save(buf, format="PNG")
    loop = asyncio.new_event_loop()
    try:
        asyncio.set_event_loop(loop)
        return loop.run_until_complete(_win_ocr_async(buf.getvalue()))
    finally:
        loop.close()


def paddle_ocr_bgr(bgr_img: np.ndarray) -> str:
    eng = get_paddle_engine()
    if eng is None or bgr_img is None or bgr_img.size == 0:
        return ""
    try:
        res = eng.ocr(bgr_img, cls=True)
        lines: list[str] = []
        if res:
            for block in res:
                if not block:
                    continue
                for item in block:
                    if isinstance(item, (list, tuple)) and len(item) >= 2:
                        txt_info = item[1]
                        if isinstance(txt_info, (list, tuple)) and len(txt_info) >= 1:
                            lines.append(str(txt_info[0]))
        return "\n".join(lines)
    except Exception:
        return ""


def recognize_crop_local(bgr_crop: np.ndarray, log_fn=None) -> tuple[list[str], str]:
    if bgr_crop is None or bgr_crop.size == 0:
        return [], ""
    h, w = bgr_crop.shape[:2]
    if w < 40 or h < 20:
        return [], ""

    vins: list[str] = []
    collected_texts: list[str] = []

    rotations = [
        ("0°", bgr_crop),
        ("90° по часовой", cv2.rotate(bgr_crop, cv2.ROTATE_90_CLOCKWISE)),
        ("270° против часовой", cv2.rotate(bgr_crop, cv2.ROTATE_90_COUNTERCLOCKWISE)),
    ]

    for rot_name, rot_img in rotations:
        paddle_txt = paddle_ocr_bgr(rot_img)
        if paddle_txt.strip():
            collected_texts.append(f"[{rot_name}]\n" + paddle_txt.strip())
            for v in extract_all_vins_from_text(paddle_txt):
                if v not in vins:
                    vins.append(v)

        up = cv2.resize(rot_img, None, fx=3.0, fy=3.0, interpolation=cv2.INTER_CUBIC)
        gray = cv2.cvtColor(up, cv2.COLOR_BGR2GRAY)
        clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
        enh = clahe.apply(gray)

        for arr in (enh, cv2.bitwise_not(enh)):
            pil_img = Image.fromarray(arr)
            txt_win = win_ocr_pil(pil_img)
            if txt_win.strip():
                collected_texts.append(txt_win.strip())
            for v in extract_all_vins_from_text(txt_win):
                if v not in vins:
                    vins.append(v)

            if pytesseract is not None:
                try:
                    txt_tess = pytesseract.image_to_string(
                        pil_img,
                        config="--oem 3 --psm 6 -c tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
                        timeout=5,
                    )
                    for v in extract_all_vins_from_text(txt_tess):
                        if v not in vins:
                            vins.append(v)
                except Exception:
                    pass

        if vins:
            if log_fn:
                log_fn(f"Локальный OCR нашёл VIN при повороте {rot_name}: {', '.join(vins)}")
            break

    uniq_lines: list[str] = []
    for block in collected_texts:
        for ln in block.splitlines():
            s = ln.strip()
            if s and s not in uniq_lines:
                uniq_lines.append(s)

    return vins, "\n".join(uniq_lines)


def _parse_date_ddmmyyyy(s: str):
    if not s:
        return None
    m = re.search(r"(\d{2}\.\d{2}\.\d{4})", s)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%d.%m.%Y").date()
    except Exception:
        return None


def parse_itsnn_page(body_text: str, dsc_rows: list[list[str]], vin: str, warranty_date_hint: str | None = None) -> str:
    today = datetime.now().date()

    date_str = None
    if warranty_date_hint and _parse_date_ddmmyyyy(warranty_date_hint):
        date_str = _parse_date_ddmmyyyy(warranty_date_hint).strftime("%d.%m.%Y")

    if not date_str:
        m = re.search(
            r"Дата завершения гарантии с учетом простоя в ГР[^\n\r]{0,300}?(\d{2}\.\d{2}\.\d{4})",
            body_text,
            re.IGNORECASE | re.DOTALL,
        )
        if m:
            date_str = m.group(1)

    if not date_str:
        m = re.search(
            r"Дата завершения гарантии[^\n\r]{0,300}?(\d{2}\.\d{2}\.\d{4})",
            body_text,
            re.IGNORECASE | re.DOTALL,
        )
        if m:
            date_str = m.group(1)

    if date_str:
        end_dt = datetime.strptime(date_str, "%d.%m.%Y").date()
        status = "НА ГАРАНТИИ ✅" if end_dt >= today else "НЕ НА ГАРАНТИИ ❌"
        summary_lines = [f"VIN: {vin}", f"СТАТУС: {status}", f"ДАТА: {date_str}"]
    else:
        summary_lines = [f"VIN: {vin}", "ГАРАНТИЯ: Дата завершения не найдена на странице"]

    pending_active_dsc: list[str] = []
    other_dsc: list[str] = []
    seen_entries: set[str] = set()

    for row in dsc_rows:
        cells = [re.sub(r"\s+", " ", c).strip() for c in row if c is not None]
        cells = [c for c in cells if c != ""]
        if len(cells) < 2:
            continue
        joined_low = " ".join(cells).lower()
        if "кампания" in joined_low and "обслужено" in joined_low:
            continue

        serviced_raw = None
        for cell in reversed(cells):
            cl = cell.lower()
            if cl in ("да", "нет"):
                serviced_raw = cl
                break

        dates_full = re.findall(r"\d{2}\.\d{2}\.\d{4}", " ".join(cells))
        dates_any = re.findall(r"\d{2}\.\d{2}\.\d{2,4}", " ".join(cells))

        end_date_obj = _parse_date_ddmmyyyy(dates_full[1]) if len(dates_full) >= 2 else (
            _parse_date_ddmmyyyy(dates_full[0]) if len(dates_full) == 1 else None
        )
        if len(dates_full) >= 2:
            end_str = dates_full[1]
        elif len(dates_any) >= 2:
            end_str = dates_any[1]
        elif len(dates_full) == 1:
            end_str = dates_full[0]
        elif len(dates_any) == 1:
            end_str = dates_any[0]
        else:
            end_str = "дата не указана"

        campaign_name = cells[0][:110] if cells else "Кампания ДСК"
        if serviced_raw is not None or len(dates_any) >= 1:
            serv_label = "Нет ⚠️" if serviced_raw == "нет" else ("Да ✅" if serviced_raw == "да" else "не указано")
            entry = f"• {campaign_name} (до {end_str}) — Обслужено: {serv_label}"
            if entry in seen_entries:
                continue
            seen_entries.add(entry)

            # Без даты окончания нельзя достоверно считать кампанию действующей.
            is_not_expired = (end_date_obj is not None) and (end_date_obj >= today)
            if serviced_raw == "нет" and is_not_expired:
                pending_active_dsc.append(entry)
            else:
                other_dsc.append(entry)

    if pending_active_dsc:
        summary_lines.append("")
        summary_lines.append("НЕВЫПОЛНЕННАЯ ДЕЙСТВУЮЩАЯ ДСК:")
        summary_lines.extend(pending_active_dsc)
    else:
        summary_lines.append("")
        summary_lines.append("НЕВЫПОЛНЕННАЯ ДЕЙСТВУЮЩАЯ ДСК: нет")

    if other_dsc:
        summary_lines.append("")
        summary_lines.append("ОСТАЛЬНЫЕ ЗАПИСИ ДСК:")
        summary_lines.extend(other_dsc)

    return "\n".join(summary_lines)


class GigaChatWebClient:
    URL = "https://giga.chat/"

    def __init__(self, profile_dir: str = GIGA_PROFILE_DIR):
        self.profile_dir = profile_dir

    def _clean_reply(self, raw: str, prompt: str, before_len: int) -> str:
        marker = prompt[:30]
        idx = raw.rfind(marker)
        chunk = raw[idx + len(marker) :] if idx != -1 else raw[before_len:]

        for cut_phrase in (
            "Не потеряйте эту переписку",
            "Спросите ГигаЧат",
            "ГигаЧат может ошибаться",
            "Думаю над ответом",
            "Быстрый ответ",
        ):
            if cut_phrase in chunk:
                chunk = chunk.split(cut_phrase, 1)[0]

        lines = []
        for ln in chunk.splitlines():
            s = ln.strip()
            if not s or s in ("Ответ", "Копировать", "Поделиться"):
                continue
            lines.append(s)
        return "\n".join(lines).strip()

    def _ask_web(self, image_path: str | None, prompt: str, keep_open: bool = True, log_fn=None) -> str | None:
        try:
            with sync_playwright() as p:
                try:
                    context = p.chromium.launch_persistent_context(
                        user_data_dir=self.profile_dir,
                        headless=False,
                        channel="chrome",
                        viewport={"width": 1280, "height": 860},
                    )
                except Exception:
                    context = p.chromium.launch_persistent_context(
                        user_data_dir=self.profile_dir,
                        headless=False,
                        channel="msedge",
                        viewport={"width": 1280, "height": 860},
                    )

                page = context.pages[0] if context.pages else context.new_page()
                if "giga.chat" not in page.url:
                    page.goto(self.URL, timeout=60000)
                page.wait_for_load_state("domcontentloaded", timeout=30000)
                time.sleep(2.0)

                new_chat = page.locator('button:has-text("Новый чат"), a:has-text("Новый чат")').first
                if new_chat.count() > 0 and new_chat.is_visible():
                    try:
                        new_chat.click(timeout=2000)
                        time.sleep(1.0)
                    except Exception:
                        pass

                before_body = page.inner_text("body")
                before_len = len(before_body)

                if image_path and os.path.exists(image_path):
                    file_inputs = page.locator('input[type="file"]')
                    if file_inputs.count() > 0:
                        file_inputs.first.set_input_files(image_path, timeout=15000)
                        time.sleep(2.5)
                    else:
                        attach_btn = page.locator(
                            'button[aria-label*="файл" i], button[aria-label*="прикреп" i], button:has-text("+")'
                        ).first
                        if attach_btn.count() > 0 and attach_btn.is_visible():
                            with page.expect_file_chooser(timeout=8000) as fc_info:
                                attach_btn.click()
                            fc_info.value.set_files(image_path)
                            time.sleep(2.5)

                prompt_box = page.locator(
                    'textarea, div[contenteditable="true"], input[placeholder*="Спросите" i]'
                ).last
                prompt_box.wait_for(state="visible", timeout=20000)
                prompt_box.click()
                try:
                    prompt_box.fill(prompt)
                except Exception:
                    page.keyboard.type(prompt, delay=10)
                time.sleep(0.5)
                prompt_box.press("Enter")

                if log_fn:
                    log_fn("GigaChat (веб): запрос отправлен, жду завершения ответа...")

                stable_ticks = 0
                last_text = ""
                for _ in range(60):
                    time.sleep(1.0)
                    body = page.inner_text("body")
                    if len(body) <= before_len + 15:
                        continue
                    thinking = ("Думаю над ответом" in body) or (
                        page.locator('button[aria-label*="останов" i], button:has-text("Остановить")').count() > 0
                    )
                    if not thinking and body == last_text:
                        stable_ticks += 1
                        if stable_ticks >= 3:
                            break
                    else:
                        stable_ticks = 0
                        last_text = body

                cleaned = self._clean_reply(last_text or page.inner_text("body"), prompt, before_len)
                # Не используем приватный API Playwright: профиль сохраняет авторизацию,
                # а контекст штатно закрывается при завершении операции.
                context.close()
                return cleaned if cleaned else None
        except Exception as e:
            if log_fn:
                log_fn(f"GigaChat (веб): ошибка ({e}).")
            return None

    def analyze_vin_and_plate(self, crop_path: str, keep_open: bool = True, log_fn=None) -> tuple[list[str], str | None]:
        prompt = (
            "На фото табличка(и) или документ ТС (включая повернутые на 90 градусов и рукописные пометки). "
            "Выпиши все 17-значные VIN-коды (например X96..., X1M...), игнорируя ОТТС/сертификаты ('01 RU...', 'E-RU...', '0000007') и массы. "
            "Затем кратко расшифруй маркировку и распознанный текст."
        )
        answer = self._ask_web(crop_path, prompt, keep_open=keep_open, log_fn=log_fn)
        if not answer:
            return [], None
        vins = extract_all_vins_from_text(answer)
        return vins, answer

    def draft_warranty_letter(
        self, defect_path: str | None, context_summary: str, keep_open: bool = True, log_fn=None
    ) -> str | None:
        prompt = (
            "Ты помощник гарантийного инженера коммерческого транспорта (ПАЗ, ГАЗ, автобусы/грузовики). "
            "Опиши дефект по приложенному фото и рукописным пометкам (если есть) и составь готовое письмо в отдел гарантии "
            "для согласования ремонта (учитывая статус гарантии и действующие ДСК/отзывные кампании, если они указаны).\n"
            f"Данные по ТС: {context_summary or 'не указаны'}\n"
            "Формат ответа:\n"
            "ДЕФЕКТ: ...\n"
            "ПИСЬМО В ГАРАНТИЮ:\n..."
        )
        return self._ask_web(defect_path, prompt, keep_open=keep_open, log_fn=log_fn)


class JarvisWarrantyApp:
    COLORS = {
        "bg": "#0F172A",
        "card": "#1E293B",
        "card_border": "#334155",
        "text": "#F8FAFC",
        "muted": "#94A3B8",
        "input_bg": "#0B1120",
        "accent_blue": "#2563EB",
        "accent_blue_hover": "#1D4ED8",
        "accent_green": "#16A34A",
        "accent_green_hover": "#15803D",
        "accent_amber": "#D97706",
        "accent_amber_hover": "#B45309",
        "accent_slate": "#475569",
        "accent_slate_hover": "#334155",
        "log_bg": "#090D16",
        "log_fg": "#38BDF8",
        "status_idle": "#475569",
        "status_work": "#EAB308",
        "status_ok": "#22C55E",
        "status_err": "#EF4444",
    }

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("ДЖАРВИС — Агент гарантии v46.0")
        self.root.geometry("780x940")
        self.root.minsize(660, 840)
        self.root.configure(bg=self.COLORS["bg"])

        self.ui_queue: queue.Queue[tuple] = queue.Queue()
        self.giga_web = GigaChatWebClient(GIGA_PROFILE_DIR)
        self._build_styles()
        self._build_layout()
        self._load_credentials()
        self._set_status("На связи", self.COLORS["status_idle"])
        self.log("ДЖАРВИС v46.0 запущен: защита пароля Windows, OCR, ITSNN, ДСК и MAX.")
        self._poll_queue()

    def _build_styles(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(
            "Card.TFrame",
            background=self.COLORS["card"],
            bordercolor=self.COLORS["card_border"],
            borderwidth=1,
            relief="solid",
        )
        style.configure(
            "StepTitle.TLabel",
            background=self.COLORS["card"],
            foreground=self.COLORS["text"],
            font=("Segoe UI", 10, "bold"),
        )

    def _make_button(self, parent, text, command, bg, hover_bg, pady=7):
        btn = tk.Button(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg="#FFFFFF",
            activebackground=hover_bg,
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            cursor="hand2",
            font=("Segoe UI", 9, "bold"),
            pady=pady,
            padx=10,
        )
        btn.bind("<Enter>", lambda e: btn.configure(bg=hover_bg) if btn["state"] != "disabled" else None)
        btn.bind("<Leave>", lambda e: btn.configure(bg=bg) if btn["state"] != "disabled" else None)
        return btn

    def _attach_text_context_menu(self, widget):
        menu = tk.Menu(widget, tearoff=0, bg=self.COLORS["card"], fg=self.COLORS["text"])

        def do_copy():
            try:
                if isinstance(widget, tk.Text):
                    if widget.tag_ranges("sel"):
                        selected = widget.get("sel.first", "sel.last")
                    else:
                        selected = widget.get("1.0", tk.END).strip()
                else:
                    if widget.selection_present():
                        selected = widget.selection_get()
                    else:
                        selected = widget.get()
                if selected:
                    self._write_clipboard(selected)
            except Exception:
                pass

        def do_paste():
            try:
                txt = pyperclip.paste() or ""
                if txt:
                    widget.insert("insert", txt)
            except Exception:
                pass

        def do_select_all():
            try:
                if isinstance(widget, tk.Text):
                    widget.tag_add("sel", "1.0", "end-1c")
                else:
                    widget.select_range(0, tk.END)
            except Exception:
                pass

        menu.add_command(label="Копировать", command=do_copy)
        menu.add_command(label="Вставить", command=do_paste)
        menu.add_separator()
        menu.add_command(label="Выделить всё", command=do_select_all)

        widget.bind("<Button-3>", lambda e: menu.tk_popup(e.x_root, e.y_root))
        widget.bind("<Control-c>", lambda e: (do_copy(), "break"))
        widget.bind("<Control-a>", lambda e: (do_select_all(), "break"))

    def _write_clipboard(self, text: str):
        try:
            pyperclip.copy(text)
        except Exception:
            pass
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self.root.update()
        except Exception:
            pass

    def _build_layout(self):
        container = tk.Frame(self.root, bg=self.COLORS["bg"], padx=18, pady=10)
        container.pack(fill="both", expand=True)

        header = tk.Frame(container, bg=self.COLORS["bg"])
        header.pack(fill="x", pady=(0, 8))

        title_box = tk.Frame(header, bg=self.COLORS["bg"])
        title_box.pack(side="left")
        tk.Label(
            title_box,
            text="ДЖАРВИС — Помощник по гарантии",
            bg=self.COLORS["bg"],
            fg=self.COLORS["text"],
            font=("Segoe UI", 14, "bold"),
        ).pack(anchor="w")
        tk.Label(
            title_box,
            text="GigaChat Веб + PaddleOCR/OCR • ITSNN (Гарантия + ДСК) • Дефект и письмо • MAX",
            bg=self.COLORS["bg"],
            fg=self.COLORS["muted"],
            font=("Segoe UI", 9),
        ).pack(anchor="w")

        self.status_badge = tk.Label(
            header,
            text="НА СВЯЗИ",
            bg=self.COLORS["status_idle"],
            fg="#FFFFFF",
            font=("Segoe UI", 8, "bold"),
            padx=10,
            pady=5,
        )
        self.status_badge.pack(side="right", anchor="center")

        auth_card = ttk.Frame(container, style="Card.TFrame", padding=8)
        auth_card.pack(fill="x", pady=(0, 7))
        ttk.Label(auth_card, text="Доступы ITSNN и режим окна GigaChat", style="StepTitle.TLabel").pack(
            anchor="w", pady=(0, 4)
        )

        auth_row = tk.Frame(auth_card, bg=self.COLORS["card"])
        auth_row.pack(fill="x", pady=(0, 4))

        self.login_entry = tk.Entry(
            auth_row,
            bg=self.COLORS["input_bg"],
            fg=self.COLORS["text"],
            insertbackground=self.COLORS["text"],
            relief="flat",
            font=("Consolas", 9),
        )
        self.login_entry.pack(side="left", fill="x", expand=True, ipady=4, padx=(0, 6))
        self._attach_text_context_menu(self.login_entry)

        self.pass_entry = tk.Entry(
            auth_row,
            bg=self.COLORS["input_bg"],
            fg=self.COLORS["text"],
            insertbackground=self.COLORS["text"],
            relief="flat",
            font=("Consolas", 9),
            show="*",
        )
        self.pass_entry.pack(side="left", fill="x", expand=True, ipady=4, padx=(0, 6))
        self._attach_text_context_menu(self.pass_entry)

        self.btn_save_auth = self._make_button(
            auth_row,
            "Сохранить",
            self._save_credentials,
            self.COLORS["accent_slate"],
            self.COLORS["accent_slate_hover"],
            pady=4,
        )
        self.btn_save_auth.pack(side="left")

        self.keep_giga_var = tk.BooleanVar(value=True)
        tk.Checkbutton(
            auth_card,
            text="Сохранять авторизацию GigaChat в отдельном профиле",
            variable=self.keep_giga_var,
            bg=self.COLORS["card"],
            fg=self.COLORS["text"],
            selectcolor=self.COLORS["input_bg"],
            activebackground=self.COLORS["card"],
            activeforeground=self.COLORS["text"],
            font=("Segoe UI", 9),
        ).pack(anchor="w")

        step1 = ttk.Frame(container, style="Card.TFrame", padding=8)
        step1.pack(fill="x", pady=(0, 7))
        ttk.Label(step1, text="01 - VIN и автоцикл (MAX -> GigaChat/OCR -> ITSNN -> MAX)", style="StepTitle.TLabel").pack(
            anchor="w", pady=(0, 5)
        )

        btn_row1 = tk.Frame(step1, bg=self.COLORS["card"])
        btn_row1.pack(fill="x", pady=(0, 5))

        self.btn_auto = self._make_button(
            btn_row1,
            "Полный автоцикл",
            self.start_full_auto_thread,
            self.COLORS["accent_green"],
            self.COLORS["accent_green_hover"],
        )
        self.btn_auto.pack(side="left", fill="x", expand=True, padx=(0, 6))

        self.btn_scan = self._make_button(
            btn_row1,
            "Считать из MAX",
            self.start_scan_thread,
            self.COLORS["accent_blue"],
            self.COLORS["accent_blue_hover"],
        )
        self.btn_scan.pack(side="left", fill="x", expand=True)

        btn_row2 = tk.Frame(step1, bg=self.COLORS["card"])
        btn_row2.pack(fill="x")

        self.btn_clip = self._make_button(
            btn_row2,
            "Из буфера (Ctrl+V)",
            self.start_clipboard_thread,
            self.COLORS["accent_slate"],
            self.COLORS["accent_slate_hover"],
            pady=5,
        )
        self.btn_clip.pack(side="left", fill="x", expand=True, padx=(0, 6))

        self.btn_file = self._make_button(
            btn_row2,
            "Из файла",
            self.start_file_thread,
            self.COLORS["accent_slate"],
            self.COLORS["accent_slate_hover"],
            pady=5,
        )
        self.btn_file.pack(side="left", fill="x", expand=True, padx=(0, 6))

        self.btn_crop = self._make_button(
            btn_row2,
            "Открыть кроп",
            self.open_last_crop,
            self.COLORS["accent_slate"],
            self.COLORS["accent_slate_hover"],
            pady=5,
        )
        self.btn_crop.pack(side="left", fill="x", expand=True)

        step2 = ttk.Frame(container, style="Card.TFrame", padding=8)
        step2.pack(fill="x", pady=(0, 7))

        top_row = tk.Frame(step2, bg=self.COLORS["card"])
        top_row.pack(fill="x")
        ttk.Label(top_row, text="02 - VIN и проверка на ITSNN", style="StepTitle.TLabel").pack(side="left")

        self.vin_state_lbl = tk.Label(
            top_row,
            text="Ожидает VIN",
            bg=self.COLORS["card"],
            fg=self.COLORS["muted"],
            font=("Segoe UI", 8, "bold"),
        )
        self.vin_state_lbl.pack(side="right")

        self.vin_entry = tk.Entry(
            step2,
            bg=self.COLORS["input_bg"],
            fg=self.COLORS["text"],
            insertbackground=self.COLORS["text"],
            relief="flat",
            font=("Consolas", 13, "bold"),
            justify="center",
        )
        self.vin_entry.pack(fill="x", pady=(5, 5), ipady=4)
        self._attach_text_context_menu(self.vin_entry)
        self.vin_entry.bind("<KeyRelease>", self._on_vin_change)
        self.vin_entry.bind("<Return>", lambda e: self.start_check_thread())

        self.btn_check = self._make_button(
            step2,
            "Проверить на ITSNN (гарантия + ДСК)",
            self.start_check_thread,
            self.COLORS["accent_slate"],
            self.COLORS["accent_slate_hover"],
        )
        self.btn_check.pack(fill="x")

        step3 = ttk.Frame(container, style="Card.TFrame", padding=8)
        step3.pack(fill="x", pady=(0, 7))
        ttk.Label(step3, text="03 - Гарантия / ДСК / дефект и письмо в гарантию", style="StepTitle.TLabel").pack(
            anchor="w", pady=(0, 4)
        )

        self.result_box = tk.Text(
            step3,
            height=9,
            bg=self.COLORS["input_bg"],
            fg=self.COLORS["text"],
            insertbackground=self.COLORS["text"],
            relief="flat",
            font=("Consolas", 9),
            padx=8,
            pady=4,
        )
        self.result_box.pack(fill="x", pady=(0, 5))
        self._attach_text_context_menu(self.result_box)

        step3_btns = tk.Frame(step3, bg=self.COLORS["card"])
        step3_btns.pack(fill="x")

        self.btn_copy = self._make_button(
            step3_btns,
            "Копировать ответ",
            self.copy_result_text,
            self.COLORS["accent_slate"],
            self.COLORS["accent_slate_hover"],
            pady=6,
        )
        self.btn_copy.pack(side="left", fill="x", expand=True, padx=(0, 6))

        self.btn_letter = self._make_button(
            step3_btns,
            "Дефект и письмо",
            self.start_letter_thread,
            self.COLORS["accent_blue"],
            self.COLORS["accent_blue_hover"],
            pady=6,
        )
        self.btn_letter.pack(side="left", fill="x", expand=True, padx=(0, 6))

        self.btn_send = self._make_button(
            step3_btns,
            "Отправить в MAX",
            self.send_to_max,
            self.COLORS["accent_amber"],
            self.COLORS["accent_amber_hover"],
            pady=6,
        )
        self.btn_send.pack(side="left", fill="x", expand=True)

        log_card = ttk.Frame(container, style="Card.TFrame", padding=8)
        log_card.pack(fill="both", expand=True)

        log_header = tk.Frame(log_card, bg=self.COLORS["card"])
        log_header.pack(fill="x", pady=(0, 3))
        ttk.Label(log_header, text="Журнал ДЖАРВИСА", style="StepTitle.TLabel").pack(side="left")

        tk.Button(
            log_header,
            text="Очистить",
            command=self._clear_log,
            bg=self.COLORS["card_border"],
            fg=self.COLORS["text"],
            relief="flat",
            bd=0,
            cursor="hand2",
            font=("Segoe UI", 8),
            padx=8,
            pady=2,
        ).pack(side="right")

        self.log_text = scrolledtext.ScrolledText(
            log_card,
            height=5,
            bg=self.COLORS["log_bg"],
            fg=self.COLORS["log_fg"],
            relief="flat",
            font=("Consolas", 9),
            padx=8,
            pady=4,
        )
        self.log_text.pack(fill="both", expand=True)
        self._attach_text_context_menu(self.log_text)

    def copy_result_text(self):
        txt = self._get_result_text()
        if not txt:
            messagebox.showwarning("Копирование", "Поле 03 пустое.")
            return
        self._write_clipboard(txt)
        self.log("Текст из поля 03 скопирован в буфер обмена.")

    def open_last_crop(self):
        if os.path.exists(LAST_CROP_FILE):
            os.startfile(LAST_CROP_FILE)
        else:
            messagebox.showinfo("Кроп", "Файл last_crop.png ещё не создан.")

    def _load_credentials(self):
        env_data = load_env_file(ENV_FILE)
        self.login_entry.delete(0, tk.END)
        self.login_entry.insert(0, env_data.get("ITSNN_LOGIN") or os.getenv("ITSNN_LOGIN", ""))
        self.pass_entry.delete(0, tk.END)
        self.pass_entry.insert(0, env_data.get("ITSNN_PASSWORD") or os.getenv("ITSNN_PASSWORD", ""))

    def _save_credentials(self):
        try:
            save_env_file(ENV_FILE, self.login_entry.get().strip(), self.pass_entry.get().strip())
        except Exception as exc:
            messagebox.showerror(
                "Не удалось сохранить доступы",
                f"Пароль не сохранён. Проверьте права Windows и повторите попытку.\\n\\n{exc}",
            )
            return
        self.log("Доступы ITSNN сохранены с защитой Windows DPAPI.")

    def _on_vin_change(self, event=None):
        val = normalize_vin_candidate(self.vin_entry.get())
        if not val:
            self.vin_state_lbl.config(text="Ожидает VIN", fg=self.COLORS["muted"])
        elif is_valid_vin(val):
            self.vin_state_lbl.config(text="Формат корректен (17 символов)", fg=self.COLORS["status_ok"])
        else:
            self.vin_state_lbl.config(text=f"Символов: {len(val)}/17", fg=self.COLORS["status_work"])

    def _set_status(self, text: str, color: str):
        self.status_badge.config(text=text.upper(), bg=color)

    def _clear_log(self):
        self.log_text.delete("1.0", tk.END)

    def log(self, text: str):
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log_text.insert(tk.END, f"[{stamp}] {text}\n")
        self.log_text.see(tk.END)

    def _set_result_text(self, text: str):
        self.result_box.delete("1.0", tk.END)
        self.result_box.insert("1.0", text)

    def _get_result_text(self) -> str:
        return self.result_box.get("1.0", tk.END).strip()

    def _poll_queue(self):
        try:
            while True:
                msg_type, payload = self.ui_queue.get_nowait()
                if msg_type == "log":
                    self.log(payload)
                elif msg_type == "status":
                    self._set_status(payload[0], payload[1])
                elif msg_type == "vin":
                    self.vin_entry.delete(0, tk.END)
                    self.vin_entry.insert(0, payload)
                    self._on_vin_change()
                elif msg_type == "focus_vin":
                    self.vin_entry.focus_set()
                elif msg_type == "open_crop":
                    self.open_last_crop()
                elif msg_type == "result":
                    self._set_result_text(payload)
                elif msg_type == "btn_scan":
                    for b in (self.btn_scan, self.btn_auto, self.btn_clip, self.btn_file):
                        b.config(state=payload)
                elif msg_type == "btn_check":
                    self.btn_check.config(state=payload)
                elif msg_type == "btn_send":
                    self.btn_send.config(state=payload)
                elif msg_type == "btn_letter":
                    self.btn_letter.config(state=payload)
                elif msg_type == "info":
                    messagebox.showinfo(payload[0], payload[1])
        except queue.Empty:
            pass
        finally:
            self.root.after(100, self._poll_queue)

    def _emit_log(self, text: str):
        self.ui_queue.put(("log", text))

    def _set_scan_buttons_state(self, state: str):
        for b in (self.btn_scan, self.btn_auto, self.btn_clip, self.btn_file):
            b.config(state=state)

    def start_scan_thread(self):
        # Все значения Tk читаются только в главном потоке.
        credentials = (self.login_entry.get().strip(), self.pass_entry.get().strip())
        keep_open = bool(self.keep_giga_var.get())
        self._set_scan_buttons_state("disabled")
        self._set_status("Сканирование", self.COLORS["status_work"])
        threading.Thread(
            target=self._scan_worker,
            args=(False, "max", None, *credentials, keep_open),
            daemon=True,
        ).start()

    def start_full_auto_thread(self):
        credentials = (self.login_entry.get().strip(), self.pass_entry.get().strip())
        keep_open = bool(self.keep_giga_var.get())
        self._set_scan_buttons_state("disabled")
        self._set_status("Автоцикл", self.COLORS["status_work"])
        threading.Thread(
            target=self._scan_worker,
            args=(True, "max", None, *credentials, keep_open),
            daemon=True,
        ).start()

    def start_clipboard_thread(self):
        credentials = (self.login_entry.get().strip(), self.pass_entry.get().strip())
        keep_open = bool(self.keep_giga_var.get())
        self._set_scan_buttons_state("disabled")
        self._set_status("Буфер обмена", self.COLORS["status_work"])
        threading.Thread(
            target=self._scan_worker,
            args=(False, "clipboard", None, *credentials, keep_open),
            daemon=True,
        ).start()

    def start_file_thread(self):
        path = filedialog.askopenfilename(
            title="Выберите фото таблички",
            filetypes=[("Изображения", "*.png *.jpg *.jpeg *.webp *.bmp"), ("Все файлы", "*.*")],
        )
        if not path:
            return
        credentials = (self.login_entry.get().strip(), self.pass_entry.get().strip())
        keep_open = bool(self.keep_giga_var.get())
        self._set_scan_buttons_state("disabled")
        self._set_status("Анализ файла", self.COLORS["status_work"])
        threading.Thread(
            target=self._scan_worker,
            args=(False, "file", path, *credentials, keep_open),
            daemon=True,
        ).start()

    def start_letter_thread(self):
        clip = ImageGrab.grabclipboard()
        defect_path = None
        if isinstance(clip, Image.Image):
            defect_bgr = cv2.cvtColor(np.array(clip.convert("RGB")), cv2.COLOR_RGB2BGR)
            cv2.imwrite(LAST_DEFECT_FILE, defect_bgr)
            defect_path = LAST_DEFECT_FILE
        elif messagebox.askyesno("Фото дефекта", "В буфере нет фото. Выбрать файл фото дефекта с диска?"):
            path = filedialog.askopenfilename(
                title="Выберите фото дефекта",
                filetypes=[("Изображения", "*.png *.jpg *.jpeg *.webp *.bmp"), ("Все файлы", "*.*")],
            )
            if path:
                pil_img = Image.open(path)
                defect_bgr = cv2.cvtColor(np.array(pil_img.convert("RGB")), cv2.COLOR_RGB2BGR)
                cv2.imwrite(LAST_DEFECT_FILE, defect_bgr)
                defect_path = LAST_DEFECT_FILE

        self.btn_letter.config(state="disabled")
        self._set_status("Письмо в гарантию", self.COLORS["status_work"])
        vin = normalize_vin_candidate(self.vin_entry.get())
        existing = self._get_result_text()
        ctx = f"VIN: {vin or 'не указан'}. {existing}"
        keep_open = bool(self.keep_giga_var.get())
        threading.Thread(target=self._letter_worker, args=(defect_path, ctx, keep_open), daemon=True).start()

    def _letter_worker(self, defect_path: str | None, ctx: str, keep_open: bool):
        try:
            self._emit_log("Формирую описание дефекта и письмо через веб-чат GigaChat...")
            draft = self.giga_web.draft_warranty_letter(defect_path, ctx, keep_open=keep_open, log_fn=self._emit_log)
            if draft:
                self.ui_queue.put(("result", draft))
                self.ui_queue.put(("status", ("Письмо готово", self.COLORS["status_ok"])))
                self._emit_log("Текст дефекта и письма добавлен в поле 03.")
            else:
                self._emit_log("Не удалось получить ответ от GigaChat.")
                self.ui_queue.put(("status", ("Ошибка ИИ", self.COLORS["status_err"])))
        except Exception as exc:
            self._emit_log(f"Ошибка подготовки письма: {exc}")
            self.ui_queue.put(("status", ("Ошибка письма", self.COLORS["status_err"])))
        finally:
            self.ui_queue.put(("btn_letter", "normal"))

    def _capture_max_image(self) -> Image.Image:
        self._emit_log("[1/3] Подключаюсь к окну MAX и снимаю область чата...")
        app = Application(backend="uia").connect(title_re=".*MAX.*", timeout=5)
        win = app.top_window()
        win.maximize()
        win.set_focus()
        time.sleep(0.4)

        rect = win.rectangle()
        bbox = (rect.left + 420, rect.top + 60, rect.right - 20, rect.bottom - 90)
        img = ImageGrab.grab(bbox=bbox)
        img.save(os.path.join(TEMP_DIR, "scan.png"))
        return img

    def _scan_worker(
        self,
        auto_run_check_and_send: bool,
        source: str,
        file_path: str | None,
        login: str = "",
        password: str = "",
        keep_open: bool = True,
    ):
        try:
            if source == "clipboard":
                clip = ImageGrab.grabclipboard()
                if not isinstance(clip, Image.Image):
                    self._emit_log("В буфере обмена нет изображения.")
                    self.ui_queue.put(("status", ("Нет фото", self.COLORS["status_err"])))
                    return
                img = clip
                img.save(os.path.join(TEMP_DIR, "scan_clip.png"))
                vins, notes = self._extract_vins(img, full_frame=True, keep_open=keep_open)
            elif source == "file" and file_path:
                img = Image.open(file_path)
                vins, notes = self._extract_vins(img, full_frame=True, keep_open=keep_open)
            else:
                img = self._capture_max_image()
                vins, notes = self._extract_vins(img, full_frame=False, keep_open=keep_open)

            extra_lines = []
            if len(vins) > 1:
                extra_lines.append("Другие найденные VIN на кадре: " + ", ".join(vins[1:]))
            if notes:
                extra_lines.append(notes)
            combined_notes = "\n\n".join(extra_lines).strip() or None

            if combined_notes:
                self.ui_queue.put(("result", combined_notes))

            vin = vins[0] if vins else None
            if vin and is_valid_vin(vin):
                self._emit_log(f"VIN определён: {vin}")
                self.ui_queue.put(("vin", vin))
                self.ui_queue.put(("status", ("VIN найден", self.COLORS["status_ok"])))
                if auto_run_check_and_send:
                    self._emit_log("[2/3] Проверяю гарантию и ДСК на ITSNN...")
                    res_text = self._run_site_check(vin, login, password)
                    if res_text:
                        combined = f"{res_text}\n\n{combined_notes}" if combined_notes else res_text
                        self.ui_queue.put(("result", combined))
                        self._emit_log(
                            "[3/3] Результат подготовлен. Автоотправка в MAX отключена: "
                            "нажмите «Отправить в MAX» и подтвердите отправку."
                        )
            else:
                self._emit_log("VIN не распознан точно — открываю кроп, проверьте/введите VIN в поле 02.")
                self.ui_queue.put(("status", ("Нужна проверка", self.COLORS["status_work"])))
                self.ui_queue.put(("open_crop", None))
                self.ui_queue.put(("focus_vin", None))
        except Exception as e:
            self._emit_log(f"Ошибка в режиме помощника: {e}")
            self.ui_queue.put(("status", ("Ошибка", self.COLORS["status_err"])))
        finally:
            self.ui_queue.put(("btn_scan", "normal"))

    def _extract_vins(
        self, pil_img: Image.Image, full_frame: bool = False, keep_open: bool = True
    ) -> tuple[list[str], str | None]:
        img = cv2.cvtColor(np.array(pil_img.convert("RGB")), cv2.COLOR_RGB2BGR)
        h_total, w_total = img.shape[:2]

        if full_frame:
            crops: list[tuple[str, np.ndarray, str | None]] = [
                ("Исходный кадр", img, LAST_CROP_FILE),
                (
                    "Центральная зона таблички",
                    img[int(h_total * 0.12) : int(h_total * 0.88), int(w_total * 0.12) : int(w_total * 0.88)],
                    None,
                ),
            ]
        else:
            crops = [
                (
                    "Правая область табличек (верх-низ)",
                    img[int(h_total * 0.15) : int(h_total * 0.95), int(w_total * 0.45) : int(w_total * 0.99)],
                    LAST_CROP_FILE,
                ),
                (
                    "Табличка ГАЗ/ПАЗ (центр-низ)",
                    img[int(h_total * 0.25) : int(h_total * 0.92), int(w_total * 0.50) : int(w_total * 0.98)],
                    None,
                ),
            ]

        for _, crop, save_path in crops:
            if save_path and crop is not None and crop.size > 0:
                try:
                    cv2.imwrite(save_path, crop)
                except Exception:
                    pass

        found_local: list[str] = []
        ocr_snippets: list[str] = []
        for label, crop, _ in crops:
            if crop is None or crop.size == 0:
                continue
            self._emit_log(f"Локальный OCR с автоповоротом: {label}...")
            v_list, raw_txt = recognize_crop_local(crop, log_fn=self._emit_log)
            for v in v_list:
                if v not in found_local:
                    found_local.append(v)
            if raw_txt:
                ocr_snippets.append(f"[{label}]\n{raw_txt}")

        if found_local:
            return found_local, "\n\n".join(ocr_snippets).strip() or None

        if os.path.exists(LAST_CROP_FILE):
            self._emit_log("Локальный OCR VIN не нашёл — отправляю last_crop.png в веб-чат GigaChat...")
            vins, notes = self.giga_web.analyze_vin_and_plate(
                LAST_CROP_FILE, keep_open=keep_open, log_fn=self._emit_log
            )
            if vins or notes:
                return vins, notes

        note_text = "\n\n".join(ocr_snippets).strip() or None
        return [], note_text

    def start_check_thread(self):
        vin = normalize_vin_candidate(self.vin_entry.get())
        if not is_valid_vin(vin):
            messagebox.showwarning("Ошибка", "VIN должен состоять из 17 символов (без I, O, Q).")
            return
        self.vin_entry.delete(0, tk.END)
        self.vin_entry.insert(0, vin)
        self._on_vin_change()

        login = self.login_entry.get().strip()
        password = self.pass_entry.get().strip()

        self.btn_check.config(state="disabled")
        self._set_status("Проверка ITSNN", self.COLORS["status_work"])
        threading.Thread(
            target=self._check_worker_wrapper,
            args=(vin, login, password),
            daemon=True,
        ).start()

    def _check_worker_wrapper(self, vin: str, login: str, password: str):
        try:
            res_text = self._run_site_check(vin, login, password)
            if res_text:
                self.ui_queue.put(("result", res_text))
        except Exception as exc:
            self._emit_log(f"Ошибка проверки VIN {vin}: {exc}")
            self.ui_queue.put(("status", ("Ошибка проверки", self.COLORS["status_err"])))
        finally:
            self.ui_queue.put(("btn_check", "normal"))

    def _find_vin_filter_input(self, page):
        vin_lbl = page.locator("text=/^\\s*VIN TC\\s*$/i").first
        if vin_lbl.count() > 0:
            try:
                box = vin_lbl.bounding_box()
                if box:
                    inputs = page.locator('input[type="text"], input:not([type])')
                    best_loc = None
                    best_dist = 999999.0
                    for i in range(inputs.count()):
                        cand = inputs.nth(i)
                        if not cand.is_visible():
                            continue
                        cbox = cand.bounding_box()
                        if not cbox:
                            continue
                        dy = abs(cbox["y"] - box["y"])
                        dx = cbox["x"] - box["x"]
                        if dy < 60 and -20 <= dx < 320:
                            dist = dy * 2 + abs(dx - 90)
                            if dist < best_dist:
                                best_dist = dist
                                best_loc = cand
                    if best_loc is not None:
                        return best_loc
            except Exception:
                pass

        for sel in (
            'input[placeholder*="VIN" i]',
            'input[aria-label*="VIN" i]',
            'input[type="text"]',
        ):
            loc = page.locator(sel).first
            if loc.count() > 0 and loc.is_visible():
                return loc
        return None

    def _extract_page_snapshot(self, page) -> tuple[str, list[list[str]], str | None]:
        try:
            snap = page.evaluate(
                """() => {
                    const parts = [];
                    const bodyTxt = document.body ? (document.body.innerText || '') : '';
                    if (bodyTxt) parts.push(bodyTxt);

                    const inputs = Array.from(document.querySelectorAll('input, textarea'));
                    for (const el of inputs) {
                        const v = (el.value || '').trim();
                        if (!v) continue;
                        const lbl = (el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.name || '').trim();
                        parts.push(lbl ? `${lbl}: ${v}` : v);
                    }

                    // Поиск даты завершения гарантии рядом с подписью по координатам
                    let warrantyDate = null;
                    const dateRe = /\\b\\d{2}\\.\\d{2}\\.\\d{4}\\b/;
                    const allEls = Array.from(document.querySelectorAll('*'));
                    const wLabel = allEls.find(el => {
                        const t = (el.innerText || '').trim().toLowerCase();
                        return t.includes('дата завершения гарантии с учетом простоя в гр') && el.children.length <= 2;
                    }) || allEls.find(el => {
                        const t = (el.innerText || '').trim().toLowerCase();
                        return t.includes('дата завершения гарантии') && !t.includes('базового') && !t.includes('без учета') && el.children.length <= 2;
                    });

                    if (wLabel) {
                        const r0 = wLabel.getBoundingClientRect();
                        let bestCandidate = null;
                        let bestScore = 999999;
                        for (const el of allEls) {
                            if (el.children.length > 0) continue;
                            const txt = (el.innerText || el.value || '').trim();
                            const m = txt.match(dateRe);
                            if (!m) continue;
                            const r1 = el.getBoundingClientRect();
                            if (r1.width === 0 && r1.height === 0) continue;
                            const dx = Math.abs((r1.left + r1.width / 2) - (r0.left + r0.width / 2));
                            const dy = (r1.top + r1.height / 2) - (r0.top + r0.height / 2);
                            if (dy >= -15 && dy <= 140 && dx <= 280) {
                                const score = Math.abs(dy - 28) * 3 + dx;
                                if (score < bestScore) {
                                    bestScore = score;
                                    bestCandidate = m[0];
                                }
                            }
                        }
                        warrantyDate = bestCandidate;
                    }

                    const dscRows = [];
                    const tables = Array.from(document.querySelectorAll('table'));
                    for (const tbl of tables) {
                        const txt = (tbl.innerText || '').toLowerCase();
                        if (txt.includes('обслужено') || txt.includes('кампания') || txt.includes('дск')) {
                            for (const tr of tbl.querySelectorAll('tr')) {
                                const cells = Array.from(tr.querySelectorAll('th, td')).map(el => (el.innerText || '').trim());
                                if (cells.length >= 2) dscRows.push(cells);
                            }
                        }
                    }

                    const dscHeader = Array.from(document.querySelectorAll('*')).find(el => {
                        const t = (el.textContent || '').trim();
                        return t === 'ДСК' && el.children.length <= 2;
                    });
                    if (dscHeader) {
                        let parent = dscHeader.parentElement;
                        for (let up = 0; up < 5 && parent; up++) {
                            const rows = Array.from(parent.querySelectorAll('[role="row"], tr'));
                            if (rows.length >= 2) {
                                for (const r of rows) {
                                    const cEls = Array.from(r.querySelectorAll('[role="gridcell"], [role="columnheader"], td, th'));
                                    const rowCells = cEls.length > 0
                                        ? cEls.map(c => (c.innerText || c.textContent || '').trim())
                                        : [(r.innerText || r.textContent || '').trim()];
                                    if (rowCells.some(Boolean)) dscRows.push(rowCells);
                                }
                                break;
                            }
                            parent = parent.parentElement;
                        }
                    }

                    return { text: parts.join('\\n'), dscRows, warrantyDate };
                }"""
            ) or {"text": "", "dscRows": [], "warrantyDate": None}
            return snap.get("text", ""), snap.get("dscRows", []), snap.get("warrantyDate")
        except Exception:
            return page.inner_text("body"), [], None

    def _run_site_check(self, vin: str, login_user: str, login_pass: str) -> str | None:
        self._emit_log(f"Открываю warranty.itsnn.ru для {vin}...")
        self.ui_queue.put(("status", ("Проверка ITSNN", self.COLORS["status_work"])))
        target_url = (
            "https://warranty.itsnn.ru/0/Nui/ViewModule.aspx"
            "#SectionModuleV2/IntVehicleSection/"
        )
        try:
            with sync_playwright() as p:
                try:
                    context = p.chromium.launch_persistent_context(
                        user_data_dir=PROFILE_DIR,
                        headless=False,
                        channel="chrome",
                        viewport={"width": 1366, "height": 900},
                    )
                except Exception:
                    context = p.chromium.launch_persistent_context(
                        user_data_dir=PROFILE_DIR,
                        headless=False,
                        channel="msedge",
                        viewport={"width": 1366, "height": 900},
                    )

                page = context.pages[0] if context.pages else context.new_page()
                page.goto(target_url, timeout=60000)
                page.wait_for_load_state("domcontentloaded", timeout=30000)
                time.sleep(2.0)

                if "NuiLogin.aspx" in page.url:
                    self._emit_log("Авторизация на NuiLogin.aspx...")
                    if login_user and login_pass:
                        user_inp = page.locator(
                            'input[type="text"], input[name*="User"], input[id*="loginEdit"]'
                        ).first
                        pass_inp = page.locator('input[type="password"]').first
                        user_inp.wait_for(state="visible", timeout=15000)
                        user_inp.fill(login_user)
                        pass_inp.fill(login_pass)
                        pass_inp.press("Enter")
                        page.wait_for_url("**/ViewModule.aspx**", timeout=60000)
                    else:
                        self._emit_log("Ожидаю вход в систему...")
                        page.wait_for_url("**/ViewModule.aspx**", timeout=90000)
                    time.sleep(2.0)

                self._emit_log("Шаг 1/3: Ввожу VIN в поле фильтра 'VIN TC' и применяю фильтр...")
                page.wait_for_selector("input", timeout=30000)
                inp = self._find_vin_filter_input(page)
                if inp is None:
                    raise RuntimeError("Не найдено поле фильтра VIN TC на странице списка ТС.")
                inp.click()
                inp.fill("")
                inp.type(vin, delay=15)
                inp.press("Enter")
                time.sleep(0.5)
                inp.press("Tab")
                try:
                    page.mouse.click(420, 220)
                except Exception:
                    pass
                time.sleep(2.5)

                self._emit_log("Шаг 2/3: Проваливаюсь в карточку автомобиля по найденному VIN...")
                opened_card = False
                for _ in range(12):
                    if "IntVehiclePage" in page.url:
                        opened_card = True
                        break
                    row_link = page.locator(f'a:has-text("{vin}"), td:has-text("{vin}"), tr:has-text("{vin}")').first
                    if row_link.count() > 0:
                        try:
                            row_link.dblclick(timeout=2000)
                        except Exception:
                            try:
                                row_link.click(timeout=2000)
                            except Exception:
                                pass
                    time.sleep(1.0)
                    if "IntVehiclePage" in page.url or "Дата завершения гарантии" in page.inner_text("body"):
                        opened_card = True
                        break

                if not opened_card:
                    self._emit_log("Карточка по клику не открылась — пробую нажать Enter на выделенной строке...")
                    page.keyboard.press("Enter")
                    time.sleep(2.0)

                self._emit_log("Шаг 3/3: Читаю гарантию и пролистываю до блока ДСК...")
                for _ in range(15):
                    cur_txt = page.inner_text("body")
                    if "Дата завершения гарантии" in cur_txt or "ДСК" in cur_txt:
                        break
                    time.sleep(1.0)
                time.sleep(1.0)

                top_txt, top_dsc, top_w_date = self._extract_page_snapshot(page)
                all_dsc_rows: list[list[str]] = list(top_dsc)
                warranty_date_hint = top_w_date

                for frac in (0.35, 0.7, 1.0):
                    try:
                        page.evaluate(f"window.scrollTo(0, document.body.scrollHeight * {frac})")
                        time.sleep(0.9)
                    except Exception:
                        pass

                mid_txt, mid_dsc, mid_w_date = self._extract_page_snapshot(page)
                all_dsc_rows.extend(mid_dsc)
                if not warranty_date_hint and mid_w_date:
                    warranty_date_hint = mid_w_date

                try:
                    dsc_loc = page.locator("text=/^\\s*ДСК\\s*$/i").last
                    if dsc_loc.count() > 0:
                        dsc_loc.scroll_into_view_if_needed(timeout=3000)
                        time.sleep(0.8)
                except Exception:
                    pass

                bot_txt, bot_dsc, bot_w_date = self._extract_page_snapshot(page)
                all_dsc_rows.extend(bot_dsc)
                if not warranty_date_hint and bot_w_date:
                    warranty_date_hint = bot_w_date

                merged_body = f"{top_txt}\n{mid_txt}\n{bot_txt}"
                try:
                    with open(ITSNN_DEBUG_FILE, "w", encoding="utf-8") as df:
                        df.write(f"URL: {page.url}\nWARRANTY_HINT: {warranty_date_hint}\n\n{merged_body}")
                except Exception:
                    pass

                result_text = parse_itsnn_page(merged_body, all_dsc_rows, vin, warranty_date_hint=warranty_date_hint)
                if "НЕ НА ГАРАНТИИ" in result_text or "не найдена" in result_text.lower():
                    self.ui_queue.put(("status", ("Проверено", self.COLORS["status_work"])))
                else:
                    self.ui_queue.put(("status", ("Готово", self.COLORS["status_ok"])))

                self._emit_log("Проверка гарантии и ДСК на ITSNN завершена.")
                context.close()
                return result_text
        except Exception as e:
            self._emit_log(f"Ошибка сайта: {e}")
            self.ui_queue.put(("status", ("Ошибка сайта", self.COLORS["status_err"])))
            return None

    def send_to_max(self):
        message = self._get_result_text()
        if not message:
            messagebox.showwarning("Ошибка", "Сначала выполните проверку VIN или подготовьте текст.")
            return
        if not messagebox.askyesno(
            "Подтверждение отправки",
            "Отправить текущий текст в MAX → «Избранное»?\n\n"
            "Передача выполняется через интерфейс MAX. После неё проверьте, "
            "что сообщение действительно появилось в чате.",
        ):
            self.log("Отправка в MAX отменена пользователем.")
            return

        self.btn_send.config(state="disabled")
        self._set_status("Отправка в MAX", self.COLORS["status_work"])
        threading.Thread(target=self._send_worker_wrapper, args=(message,), daemon=True).start()

    def _send_worker_wrapper(self, message: str):
        try:
            self._run_send_to_max(message, show_popup=True)
        finally:
            self.ui_queue.put(("btn_send", "normal"))

    def _run_send_to_max(self, message: str, show_popup: bool = True):
        try:
            self._emit_log("Подключаюсь к MAX и проверяю чат «Избранное»...")
            pyperclip.copy(message)
            app = Application(backend="uia").connect(title_re=".*MAX.*", timeout=10)
            win = app.top_window()
            win.maximize()
            win.set_focus()
            time.sleep(0.5)

            chat = win.child_window(title="Избранное", auto_id="ChatDelegate", control_type="Button")
            if not chat.exists(timeout=5):
                raise RuntimeError("Не найден чат «Избранное». Отправка отменена.")
            chat.wait("visible", timeout=5)
            chat.click_input()
            time.sleep(1.0)

            # Не используем координаты окна: они зависят от разрешения и масштаба.
            editors = []
            for control in win.descendants(control_type="Edit"):
                try:
                    if control.is_visible() and control.is_enabled():
                        editors.append(control)
                except Exception:
                    continue
            if not editors:
                raise RuntimeError(
                    "Не найдено поле ввода сообщения MAX. Ничего не отправлено."
                )

            composer = editors[-1]
            composer.click_input()
            time.sleep(0.2)
            keyboard.send_keys("^v")
            time.sleep(0.3)
            keyboard.send_keys("{ENTER}")

            self._emit_log(
                "Команда отправки передана интерфейсу MAX. Проверьте наличие сообщения в чате."
            )
            self.ui_queue.put(("status", ("Проверьте MAX", self.COLORS["status_work"])))
            if show_popup:
                self.ui_queue.put(
                    ("info", ("Проверьте MAX", "Команда отправки передана. "
                     "Убедитесь, что сообщение появилось в чате «Избранное»."))
                )
        except Exception as e:
            self._emit_log(f"Ошибка отправки в MAX: {e}")
            self.ui_queue.put(("status", ("Ошибка отправки", self.COLORS["status_err"])))


if __name__ == "__main__":
    root = tk.Tk()
    app = JarvisWarrantyApp(root)
    root.mainloop()