#!/usr/bin/env python
# -*- coding: utf-8 -*-

'''
================================================================================
Desarrollador: Cristian M. Veliz Cano
Nombre del Software: "GitHub Repo ZIP Downloader"
Versión: v_01
Distribución: Gratuita / Open Source
================================================================================

Analiza repositorios públicos de GitHub desde una lista de URLs y los descarga
como ZIP mediante el endpoint codeload, el mismo que usa el botón "Code ->
Download ZIP" del sitio.

Requisitos:
    pip install PyQt5 requests

Notas:
    - Sin token: 60 consultas/hora por IP. Con token: 5.000/hora, pero ese
      cupo es el mismo que consume cualquier otro programa que use el token.
    - Token clásico: basta 'public_repo'. Fine-grained: Public repositories
      (read) + Contents (Read). Sólo use scope 'repo' para repos privados.
    - El ZIP de GitHub NO incluye archivos de Git LFS ni submódulos: los
      archivos LFS bajan como puntero de texto. Limitación de GitHub.
    - Las URLs que no son de GitHub se leen como sitios: se extraen los
      enlaces a repositorios que contengan (máx. 500, un nivel).
================================================================================

Alojado en Mega:    https://mega.nz/file/qo03FQZL#og8yVwx22SYKALMhv1Vn4FPnh1aOyn7p_wOovHTEOn0
'''

import sys, os, re, csv, time
from urllib.parse import quote

import requests

from PyQt5.QtWidgets import (
    QApplication, QWidget, QLabel, QHBoxLayout, QVBoxLayout, QTextEdit,
    QPushButton, QMessageBox, QSpacerItem, QSizePolicy, QProgressBar, QFileDialog,
    QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView, QLineEdit, QSpinBox
)
from PyQt5.QtGui import QIcon, QDesktopServices
from PyQt5.QtCore import Qt, QThread, pyqtSignal, QUrl

from concurrent.futures import ThreadPoolExecutor, as_completed


class Path_File_Ico:
    @staticmethod
    def resource_path(relativa):
        try:
            base = sys._MEIPASS
        except Exception:
            base = os.path.abspath(".")
        return os.path.join(base, relativa)


UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36')

HEAD_HTML = {
    'User-Agent': UA,
    'Accept': 'text/html,application/xhtml+xml,*/*;q=0.8',
    'Accept-Language': 'es-ES,es;q=0.9,en;q=0.8',
}
HEAD_API = {
    'User-Agent': UA,
    'Accept': 'application/vnd.github+json',
    'X-GitHub-Api-Version': '2022-11-28',
}

REPO_RE = re.compile(r'github\.com[/:]([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)')
BARE_RE = re.compile(r'^([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)$')
GH_LINK_RE = re.compile(r'github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)')
NOISE = {
    'sponsors', 'login', 'join', 'features', 'marketplace', 'explore', 'topics',
    'orgs', 'apps', 'about', 'pricing', 'site', 'contact', 'security', 'readme',
    'collections', 'trending', 'new', 'settings', 'notifications', 'codespaces',
    'mobile', 'enterprise', 'pulls', 'issues', 'search', 'dashboard', 'account',
    'users', 'organizations', 'solutions', 'customer-stories',
}
MAX_LINKS = 500


def parse_repo(text):
    """Acepta URL completa, URL con query, .git, /tree/... o owner/repo pelado."""
    u = text.strip().split('#')[0].split('?')[0].rstrip('/')
    u = re.sub(r'\.git$', '', u)
    m = REPO_RE.search(u)
    if m:
        return m.group(1), m.group(2)
    m = BARE_RE.match(u)
    if m:
        return m.group(1), m.group(2)
    return None


def safe_name(name, fallback="repo"):
    name = re.sub(r'[\\/:*?"<>|]+', '_', name).strip().strip('.')
    return name[:120] if name else fallback


def is_online(timeout=2):
    for url in ("https://www.google.com/generate_204", "https://1.1.1.1"):
        try:
            requests.get(url, timeout=timeout)
            return True
        except Exception:
            continue
    return False


# ==============================================================================
# Verificación de token
# ==============================================================================
class TokenCheck(QThread):
    result = pyqtSignal(bool, str)

    def __init__(self, token, parent=None):
        super().__init__(parent)
        self.token = token

    def run(self):
        import datetime
        h = dict(HEAD_API)
        h['Authorization'] = f'Bearer {self.token}'
        try:
            u = requests.get("https://api.github.com/user", headers=h, timeout=20)
            if u.status_code == 401:
                self.result.emit(False, "Token inválido o expirado (401).")
                return
            if u.status_code != 200:
                self.result.emit(False, f"Respuesta inesperada: HTTP {u.status_code}")
                return
            login = u.json().get("login", "?")
            r = requests.get("https://api.github.com/rate_limit", headers=h, timeout=20)
            if r.status_code != 200:
                self.result.emit(True, f"Token válido ({login}). No se pudo leer la cuota.")
                return
            core = r.json().get("resources", {}).get("core", {})
            rem = core.get("remaining", "?")
            reset = core.get("reset", 0)
            hora = datetime.datetime.fromtimestamp(reset).strftime("%H:%M:%S") if reset else "?"
            self.result.emit(True, f"Token válido ({login}). Cuota: {rem}/5000. Reinicia {hora}.")
        except Exception as e:
            self.result.emit(False, f"Error de red: {e}")


# ==============================================================================
# Hilo de análisis de metadatos
# ==============================================================================
class MetaWorker(QThread):
    info = pyqtSignal(str, str, str, str, str, str, str)
    log = pyqtSignal(str)
    done = pyqtSignal(int)
    error = pyqtSignal(str)

    def __init__(self, targets, token="", parent=None):
        super().__init__(parent)
        self.targets = targets
        self.token = token
        self._stop = False
        self._seen = set()
        self.session = requests.Session()
        self.count = 0

    def stop(self):
        self._stop = True

    def _api_headers(self):
        h = dict(HEAD_API)
        if self.token:
            h['Authorization'] = f'Bearer {self.token}'
        return h

    def run(self):
        try:
            for kind, a, b in self.targets:
                if self._stop:
                    break
                if kind == "site":
                    self.expand_site(a)
                    continue
                if (a, b) in self._seen:
                    continue
                self._seen.add((a, b))
                self.count += 1
                try:
                    self.probe(a, b)
                except Exception as e:
                    self.log.emit(f"[!] {a}/{b}: {e}")
                time.sleep(0.3)
        except Exception as e:
            self.error.emit(str(e))
        self.done.emit(self.count)

    def expand_site(self, url):
        """Sitio externo: extrae de su HTML los enlaces a repositorios."""
        self.log.emit(f"[*] Leyendo sitio: {url}")
        try:
            r = self.session.get(url, headers=HEAD_HTML, timeout=30)
        except Exception as e:
            self.log.emit(f"[!] Sitio {url}: {e}")
            return

        if r.status_code != 200:
            self.log.emit(f"[!] Sitio {url}: HTTP {r.status_code}")
            return

        hallados = []
        for owner, repo in GH_LINK_RE.findall(r.text):
            if owner.lower() in NOISE:
                continue
            repo = re.sub(r'\.git$', '', repo)
            if (owner, repo) in self._seen or (owner, repo) in hallados:
                continue
            hallados.append((owner, repo))
            if len(hallados) >= MAX_LINKS:
                break

        self.log.emit(f"[+] {len(hallados)} enlace(s) hallados en el sitio.")
        for owner, repo in hallados:
            if self._stop:
                return
            self._seen.add((owner, repo))
            self.count += 1
            try:
                self.probe(owner, repo)
            except Exception as e:
                self.log.emit(f"[!] {owner}/{repo}: {e}")
            time.sleep(0.3)

    def probe(self, owner, repo):
        api = f"https://api.github.com/repos/{owner}/{repo}"
        r = self.session.get(api, headers=self._api_headers(), timeout=30)

        if r.status_code == 200:
            d = r.json()
            lic = ((d.get("license") or {}).get("spdx_id")) or "—"
            self.info.emit(
                owner, repo,
                (d.get("description") or "")[:220],
                d.get("default_branch") or "main",
                str(d.get("size") or 0),
                lic,
                str(d.get("stargazers_count") or 0),
            )
            return

        if r.status_code == 404:
            self.log.emit(f"[!] {owner}/{repo}: no existe o es privado.")
            self.info.emit(owner, repo, "(no encontrado o privado)", "main", "0", "—", "0")
            return

        if r.status_code in (403, 429):
            self.log.emit(f"[!] Límite de API alcanzado. Rama detectada por HTML: {owner}/{repo}")

        branch = self.scrape_branch(owner, repo)
        self.info.emit(owner, repo, "", branch, "0", "—", "0")

    def scrape_branch(self, owner, repo):
        """Plan B: lee la rama por defecto del HTML público del repo."""
        try:
            r = self.session.get(f"https://github.com/{owner}/{repo}",
                                 headers=HEAD_HTML, timeout=30)
            m = re.search(r'"defaultBranch":"([^"]+)"', r.text)
            if m:
                return m.group(1)
            m = re.search(r'data-default-branch="([^"]+)"', r.text)
            if m:
                return m.group(1)
        except Exception:
            pass
        return "main"


# ==============================================================================
# Hilo de descargas ZIP
# ==============================================================================
class ZipWorker(QThread):
    progress = pyqtSignal(int)
    speed = pyqtSignal(float)
    log = pyqtSignal(str)
    finished = pyqtSignal()
    error = pyqtSignal(str)

    def __init__(self, items, folder, max_threads, token="", parent=None):
        super().__init__(parent)
        self.items = items
        self.folder = folder
        self.max_threads = max_threads
        self.token = token
        self._run = True

    def stop(self):
        self._run = False

    def run(self):
        total = len(self.items) or 1
        completed = 0
        with ThreadPoolExecutor(max_workers=self.max_threads) as ex:
            futures = [ex.submit(self.one, o, r, b) for o, r, b in self.items]
            for fut in as_completed(futures):
                if not self._run:
                    break
                try:
                    fut.result()
                except Exception as e:
                    self.error.emit(str(e))
                completed += 1
                self.progress.emit(int(completed / total * 100))
        self.finished.emit()

    def one(self, owner, repo, branch):
        if not self._run:
            return

        sess = requests.Session()
        headers = dict(HEAD_HTML)
        headers['Accept'] = 'application/zip,*/*'
        if self.token:
            headers['Authorization'] = f'Bearer {self.token}'
        sess.headers.update(headers)

        url = (f"https://codeload.github.com/{owner}/{repo}"
               f"/zip/refs/heads/{quote(branch, safe='')}")
        r = sess.get(url, stream=True, timeout=90)

        if r.status_code != 200:
            raise Exception(f"{owner}/{repo}: HTTP {r.status_code} (rama {branch})")

        filename = f"{safe_name(owner)}__{safe_name(repo)}.zip"
        path = os.path.join(self.folder, filename)
        base, ext = os.path.splitext(path)
        n = 1
        while os.path.exists(path):
            path = f"{base} ({n}){ext}"
            n += 1

        downloaded = 0
        t0 = time.time()

        with open(path, "wb") as f:
            for chunk in r.iter_content(65536):
                if not self._run:
                    return
                if chunk:
                    f.write(chunk)
                    downloaded += len(chunk)
                    el = time.time() - t0
                    if el > 0.4:
                        self.speed.emit((downloaded / 1024) / el)

        self.log.emit(f"[OK] {filename}  ({downloaded / 1048576:.1f} MB)")


# ==============================================================================
# Ventana principal
# ==============================================================================
class GitHubZipTool(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("GitHub Repo ZIP Downloader v1")
        self.setWindowIcon(QIcon(Path_File_Ico.resource_path(os.path.join("Ico", "1.ico"))))
        self.threads_value = 4
        self.repos = []
        self.worker = None
        self.zip_worker = None

        self.setStyleSheet("""
            QWidget { background-color:#1e1e1e; color:#fff; font-family:'Segoe UI',sans-serif; }
            QLabel { font-size:15px; color:#bbbbbb; }
            QTextEdit, QTableWidget, QLineEdit {
                background-color:#2e2e2e; color:#fff; border:1px solid #444;
                border-radius:8px; padding:6px; font-size:13px;
                selection-background-color:#007acc;
            }
            QHeaderView::section {
                background-color:#007acc; color:#fff; padding:6px; border:none; font-weight:bold;
            }
            QPushButton {
                background-color:#007acc; color:#fff; border:none; border-radius:8px;
                padding:9px 16px; font-size:14px; font-weight:bold;
            }
            QPushButton:hover { background-color:#005f9e; }
            QPushButton:pressed { background-color:#004a7a; }
            QPushButton:disabled { background-color:#3a3a3a; color:#888; }
            QProgressBar { border:1px solid #444; border-radius:5px; text-align:center; }
            QProgressBar::chunk { background:#00c3ff; }
        """)

        lay = QVBoxLayout()
        lay.setContentsMargins(12, 12, 12, 12)

        title = QLabel("GitHub Repo ZIP Downloader v1")
        title.setAlignment(Qt.AlignCenter)
        title.setStyleSheet("""
            font-size:22px; font-weight:bold; color:#007acc;
            border-bottom:2px solid #005f9e; padding:10px;
        """)
        lay.addWidget(title)
        lay.addSpacing(6)

        row_help = QHBoxLayout()
        row_help.addItem(QSpacerItem(20, 10, QSizePolicy.Expanding, QSizePolicy.Minimum))
        self.btn_help = QPushButton("Ocultar ayuda")
        self.btn_help.setFixedWidth(120)
        self.btn_help.setStyleSheet("""
            QPushButton { background-color:#2a2a2a; font-size:12px; padding:5px; }
            QPushButton:hover { background-color:#3a3a3a; }
        """)
        self.btn_help.clicked.connect(self.toggle_help)
        row_help.addWidget(self.btn_help)
        lay.addLayout(row_help)

        self.cabecera = QLabel(
            "<b>QUÉ HACE</b><br>"
            "Toma URLs de repositorios públicos de GitHub, consulta sus datos (rama, tamaño, "
            "licencia, estrellas) y los descarga como ZIP por <i>codeload</i>, el mismo canal que usa "
            "el botón verde <i>Code → Download ZIP</i> del sitio. Si pega una URL que no es de GitHub, "
            "la lee como sitio y extrae los enlaces a repositorios que contenga, hasta 500 y un solo nivel.<br><br>"
            "<b>RECOMENDACIONES</b><br>"
            "• Analice primero y mire la columna <i>Tamaño</i>: un repo de 500 MB tarda y puede cortarse.<br>"
            "• Baje en tandas cortas, no 300 de golpe. Deje <i>Simultáneas</i> en 2 o 3 si la conexión es floja.<br>"
            "• Doble clic en la fila abre el repo en el navegador: confirme que es el que quiere antes de bajarlo.<br>"
            "• El ZIP no incluye Git LFS ni submódulos. Los archivos LFS bajan como un puntero de texto.<br>"
            "• Revise la licencia antes de redistribuir: la columna <i>Licencia</i> sale del propio repo.<br>"
            "• Un repo privado o borrado aparece como <i>(no encontrado o privado)</i> y fallará al bajar.<br><br>"
            "<b>SOBRE EL TOKEN</b><br>"
            "Es opcional y no se va a ningún lado: vive sólo en la memoria del programa, no se escribe "
            "en disco, no pasa por servidores de terceros. Viaja cifrado por HTTPS únicamente a "
            "<i>api.github.com</i> y <i>codeload.github.com</i>, donde GitHub lo lee y lo descarta. "
            "Al cerrar la ventana desaparece. Sirve para subir el límite de 60 a 5.000 consultas por hora "
            "y para repos privados; el cupo es compartido con cualquier otro programa que use ese mismo token.")
        self.cabecera.setWordWrap(True)
        self.cabecera.setTextFormat(Qt.RichText)
        self.cabecera.setStyleSheet("""
            QLabel { background:#221c10; color:#d9bf8c; border:1px solid #5c4a20;
                     border-radius:8px; padding:10px; font-size:12px; }
        """)
        lay.addWidget(self.cabecera)

        lay.addWidget(QLabel("URL(s) de repositorio o de sitio con enlaces (una por línea):"))

        self.input_text = QTextEdit()
        self.input_text.setMaximumHeight(110)
        self.input_text.setPlaceholderText(
            "https://github.com/usuario/repositorio\n\n"
            "o también:  usuario/repositorio\n\n"
            "o un sitio con enlaces:  https://librosgratis.dev")
        lay.addWidget(self.input_text)

        row_tok = QHBoxLayout()
        row_tok.addWidget(QLabel("Token (opcional):"))
        self.input_token = QLineEdit()
        self.input_token.setEchoMode(QLineEdit.Password)
        self.input_token.setPlaceholderText(
            "ghp_... o github_pat_... — sólo se usa en memoria")
        row_tok.addWidget(self.input_token)

        self.btn_token = QPushButton("Probar")
        self.btn_token.setFixedWidth(90)
        self.btn_token.clicked.connect(self.test_token)
        row_tok.addWidget(self.btn_token)
        lay.addLayout(row_tok)

        self.lbl_token = QLabel(
            "Clásico: marque 'public_repo' (o ningún scope, para sólo leer). "
            "Fine-grained: Public repositories (read) + Contents (Read). "
            "Privados: scope 'repo'.")
        self.lbl_token.setWordWrap(True)
        self.lbl_token.setStyleSheet("color:#8fa8bb; font-size:12px;")
        lay.addWidget(self.lbl_token)

        row = QHBoxLayout()
        self.btn_analyze = QPushButton("Analizar")
        self.btn_analyze.clicked.connect(self.start_analyze)
        row.addWidget(self.btn_analyze)

        self.btn_stop = QPushButton("Detener")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.stop_analyze)
        row.addWidget(self.btn_stop)

        self.btn_clear_in = QPushButton("Limpiar")
        self.btn_clear_in.clicked.connect(self.input_text.clear)
        row.addWidget(self.btn_clear_in)

        row.addItem(QSpacerItem(20, 10, QSizePolicy.Expanding, QSizePolicy.Minimum))

        self.btn_add = QPushButton("Agregar URL")
        self.btn_add.setStyleSheet("""
            QPushButton { background-color:#f39c12; border-radius:8px; }
            QPushButton:hover { background-color:#d68910; }
            QPushButton:pressed { background-color:#b9770e; }
        """)
        self.btn_add.clicked.connect(self.add_single)
        row.addWidget(self.btn_add)
        lay.addLayout(row)

        lay.addSpacing(8)

        self.lbl_status = QLabel("Listo.")
        lay.addWidget(self.lbl_status)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["Repositorio", "Descripción", "Rama", "Tamaño", "Licencia", "Estrellas", "URL ZIP"])
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Interactive)
        hh.setStretchLastSection(True)
        self.table.setColumnWidth(0, 200)
        self.table.setColumnWidth(1, 300)
        self.table.setColumnWidth(2, 110)
        self.table.setColumnWidth(3, 90)
        self.table.setColumnWidth(4, 90)
        self.table.setColumnWidth(5, 75)
        self.table.setTextElideMode(Qt.ElideMiddle)
        self.table.setWordWrap(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.cellDoubleClicked.connect(lambda r, c: self.visit_selected())
        lay.addWidget(self.table)

        row_pb = QHBoxLayout()
        self.bar = QProgressBar()
        self.bar.setValue(0)
        self.bar.setVisible(False)
        row_pb.addWidget(self.bar)

        self.lbl_speed = QLabel("0 KB/s")
        self.lbl_speed.setVisible(False)
        row_pb.addWidget(self.lbl_speed)

        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setVisible(False)
        self.btn_cancel.clicked.connect(self.cancel_download)
        row_pb.addWidget(self.btn_cancel)
        lay.addLayout(row_pb)

        row2 = QHBoxLayout()
        self.btn_visit = QPushButton("Visitar repo")
        self.btn_visit.clicked.connect(self.visit_selected)
        row2.addWidget(self.btn_visit)

        self.btn_copy = QPushButton("Copiar URLs ZIP")
        self.btn_copy.clicked.connect(self.copy_zip_urls)
        row2.addWidget(self.btn_copy)

        self.btn_export = QPushButton("Exportar CSV")
        self.btn_export.clicked.connect(self.export_list)
        row2.addWidget(self.btn_export)

        self.btn_clear_out = QPushButton("Vaciar tabla")
        self.btn_clear_out.clicked.connect(self.clear_table)
        row2.addWidget(self.btn_clear_out)

        row2.addWidget(QLabel("Simultáneas:"))
        self.spin_threads = QSpinBox()
        self.spin_threads.setRange(1, 8)
        self.spin_threads.setValue(self.threads_value)
        self.spin_threads.setFixedWidth(60)
        self.spin_threads.valueChanged.connect(self.set_threads)
        row2.addWidget(self.spin_threads)

        row2.addItem(QSpacerItem(20, 10, QSizePolicy.Expanding, QSizePolicy.Minimum))

        self.btn_dl_sel = QPushButton("Descargar seleccionado")
        self.btn_dl_sel.setStyleSheet("""
            QPushButton { background-color:#f39c12; border-radius:8px; }
            QPushButton:hover { background-color:#d68910; }
            QPushButton:pressed { background-color:#b9770e; }
        """)
        self.btn_dl_sel.clicked.connect(lambda: self.start_download(True))
        row2.addWidget(self.btn_dl_sel)

        self.btn_dl_all = QPushButton("Descargar todo")
        self.btn_dl_all.setStyleSheet("""
            QPushButton { background-color:#2ecc71; border-radius:8px; }
            QPushButton:hover { background-color:#27ae60; }
            QPushButton:pressed { background-color:#219150; }
        """)
        self.btn_dl_all.clicked.connect(lambda: self.start_download(False))
        row2.addWidget(self.btn_dl_all)

        lay.addLayout(row2)
        self.setLayout(lay)
        self.center_on_screen()

    # ------------------------------------------------------------------
    def center_on_screen(self):
        g = QApplication.primaryScreen().availableGeometry()
        self.setGeometry((g.width() - 1000) // 2, (g.height() - 720) // 2, 1000, 720)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.close()

    @staticmethod
    def zip_url(owner, repo, branch):
        return (f"https://codeload.github.com/{owner}/{repo}"
                f"/zip/refs/heads/{quote(branch, safe='')}")

    @staticmethod
    def repo_url(owner, repo):
        return f"https://github.com/{owner}/{repo}"

    def test_token(self):
        tok = self.input_token.text().strip()
        if not tok:
            self.lbl_token.setText("Pegue un token primero.")
            return
        self.btn_token.setEnabled(False)
        self.lbl_token.setStyleSheet("color:#8fa8bb; font-size:12px;")
        self.lbl_token.setText("Verificando...")
        self.tc = TokenCheck(tok)
        self.tc.result.connect(self.on_token_result)
        self.tc.start()

    def on_token_result(self, ok, msg):
        self.btn_token.setEnabled(True)
        self.lbl_token.setText(msg)
        self.lbl_token.setStyleSheet(
            "color:#7fe08a; font-size:12px;" if ok else "color:#e07f7f; font-size:12px;")

    def toggle_help(self):
        visible = not self.cabecera.isVisible()
        self.cabecera.setVisible(visible)
        self.btn_help.setText("Ocultar ayuda" if visible else "Mostrar ayuda")

    # ------------------------------------------------------------------
    def parse_input(self):
        """Devuelve destinos: ('repo', owner, repo) o ('site', url, '')."""
        out = []
        for line in self.input_text.toPlainText().splitlines():
            line = line.strip()
            if not line:
                continue
            p = parse_repo(line)
            if p:
                t = ("repo", p[0], p[1])
                if t not in out:
                    out.append(t)
                continue
            if line.startswith("http://") or line.startswith("https://"):
                t = ("site", line, "")
                if t not in out:
                    out.append(t)
        return out

    def start_analyze(self):
        if not is_online():
            QMessageBox.critical(self, "Error", "Sin conexión a Internet.")
            return

        targets = self.parse_input()
        if not targets:
            QMessageBox.warning(self, "Atención",
                                "No se reconoció ninguna URL de repositorio ni de sitio.")
            return

        self.clear_table()
        self.btn_analyze.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.lbl_status.setText("Analizando...")

        self.worker = MetaWorker(targets, self.input_token.text().strip())
        self.worker.info.connect(self.on_info)
        self.worker.log.connect(lambda s: self.lbl_status.setText(s))
        self.worker.done.connect(self.on_done)
        self.worker.error.connect(lambda s: QMessageBox.critical(self, "Error", s))
        self.worker.start()

    def stop_analyze(self):
        if self.worker:
            self.worker.stop()
            self.lbl_status.setText("Detenido.")

    def on_info(self, owner, repo, desc, branch, size_kb, lic, stars):
        self.repos.append((owner, repo, branch))
        r = self.table.rowCount()
        self.table.insertRow(r)
        try:
            mb = f"{int(size_kb) / 1024:.1f} MB" if int(size_kb) else "—"
        except Exception:
            mb = "—"
        valores = [f"{owner}/{repo}", desc, branch, mb, lic, stars,
                   self.zip_url(owner, repo, branch)]
        for c, v in enumerate(valores):
            self.table.setItem(r, c, QTableWidgetItem(v))
        self.lbl_status.setText(f"Analizados: {len(self.repos)}")

    def on_done(self, total):
        self.btn_analyze.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.lbl_status.setText(f"Finalizado. {total} repositorio(s) en la lista.")

    def add_single(self):
        """Agrega filas sin consultar la API, con rama 'main' por defecto."""
        repos = [t for t in self.parse_input() if t[0] == "repo"]
        if not repos:
            QMessageBox.warning(self, "Atención",
                                "No se reconoció ninguna URL de repositorio válida.")
            return
        nuevos = 0
        for _, owner, repo in repos:
            if (owner, repo, "main") in self.repos:
                continue
            self.on_info(owner, repo, "(sin analizar)", "main", "0", "—", "0")
            nuevos += 1
        self.lbl_status.setText(f"Agregados sin analizar: {nuevos}")

    # ------------------------------------------------------------------
    def selected_rows(self):
        return sorted({i.row() for i in self.table.selectedIndexes()})

    def visit_selected(self):
        rows = self.selected_rows()
        if not rows:
            QMessageBox.warning(self, "Atención", "Seleccione al menos una fila.")
            return
        for r in rows:
            owner, repo, _ = self.repos[r]
            QDesktopServices.openUrl(QUrl(self.repo_url(owner, repo)))

    def copy_zip_urls(self):
        if not self.table.rowCount():
            return
        urls = [self.table.item(r, 6).text() for r in range(self.table.rowCount())]
        QApplication.clipboard().setText("\n".join(urls))
        self.lbl_status.setText(f"{len(urls)} URL(s) ZIP copiadas al portapapeles.")

    def export_list(self):
        if not self.table.rowCount():
            QMessageBox.warning(self, "Atención", "La tabla está vacía.")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Guardar listado", "repos_github", "CSV (*.csv);;Texto (*.txt)")
        if not path:
            return
        delim = "\t" if path.lower().endswith(".txt") else ","
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f, delimiter=delim)
            w.writerow(["Repositorio", "Descripción", "Rama", "Tamaño",
                        "Licencia", "Estrellas", "URL ZIP"])
            for r in range(self.table.rowCount()):
                w.writerow([self.table.item(r, c).text() for c in range(7)])
        self.lbl_status.setText(f"Exportado: {os.path.basename(path)}")

    def clear_table(self):
        self.table.setRowCount(0)
        self.repos = []
        self.lbl_status.setText("Tabla vacía.")

    # ------------------------------------------------------------------
    def start_download(self, solo_seleccion):
        if not self.repos:
            QMessageBox.warning(self, "Atención", "No hay repositorios en la lista.")
            return

        if solo_seleccion:
            rows = self.selected_rows()
            if not rows:
                QMessageBox.warning(self, "Atención", "Seleccione al menos una fila.")
                return
            items = [self.repos[r] for r in rows]
        else:
            items = list(self.repos)

        folder = QFileDialog.getExistingDirectory(self, "Carpeta de destino")
        if not folder:
            return

        self.set_ui_busy(True)
        self.bar.setVisible(True)
        self.bar.setValue(0)
        self.lbl_speed.setVisible(True)
        self.btn_cancel.setVisible(True)

        self.zip_worker = ZipWorker(items, folder, self.threads_value,
                                    self.input_token.text().strip())
        self.zip_worker.progress.connect(self.bar.setValue)
        self.zip_worker.speed.connect(
            lambda s: self.lbl_speed.setText(f"{s:.1f} KB/s"))
        self.zip_worker.log.connect(lambda s: self.lbl_status.setText(s))
        self.zip_worker.error.connect(lambda m: self.lbl_status.setText(f"Error: {m}"))
        self.zip_worker.finished.connect(self.dl_finished)
        self.zip_worker.start()

    def cancel_download(self):
        if self.zip_worker:
            self.zip_worker.stop()
            self.lbl_status.setText("Cancelado.")

    def dl_finished(self):
        self.set_ui_busy(False)
        self.bar.setVisible(False)
        self.lbl_speed.setVisible(False)
        self.btn_cancel.setVisible(False)
        self.lbl_status.setText("Descargas terminadas.")
        QMessageBox.information(self, "Fin", "Proceso de descarga terminado.")

    def set_ui_busy(self, busy):
        #for b in (self.btn_analyze, self.btn_add, self.btn_dl_sel, self.btn_dl_all):
        for b in (self.btn_analyze, self.btn_add, self.btn_dl_sel, self.btn_dl_all, self.btn_token):
            b.setEnabled(not busy)

    def set_threads(self, v):
        self.threads_value = v


##=========================================================================================
if __name__ == "__main__":
    app = QApplication(sys.argv)
    w = GitHubZipTool()
    w.show()
    sys.exit(app.exec_())
##=========================================================================================