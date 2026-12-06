import os
import io
import json
import time
import uuid
import base64
import hashlib
import mimetypes
from datetime import datetime, timezone, timedelta
from flask import Flask, request, jsonify, render_template, send_from_directory
import gspread
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload

app = Flask(__name__)

# ================= KONFIGURASI GOOGLE SHEETS, DRIVE & UPLOAD =================
SPREADSHEET_ID = os.environ.get("SPREADSHEET_ID", "1PhYGnu5iKlaN3PZERBx_mLRyDYKqTeSCuf_qmB7jocg")
CREDENTIALS_FILE = os.environ.get("GOOGLE_CREDENTIALS", "credentials.json")
DRIVE_PPDB_FOLDER_ID = os.environ.get("DRIVE_PPDB_FOLDER_ID", "1uv1XGVGuKJhhM4JhKpiPAPEFU031tKIQ").strip()
DRIVE_PPDB_FOLDER_NAME = "Berkas_PPDB_LMS_LISABEL"

DEFAULT_STUDENT_PASSWORD = "siswa123"
UPLOAD_PPDB_DIR = os.path.join("static", "uploads", "ppdb")
os.makedirs(UPLOAD_PPDB_DIR, exist_ok=True)

CACHE_TTL_SECONDS = 25
SHEET_CACHE = {}
SPREADSHEET_HANDLE_CACHE = {"client": None, "ss": None, "ts": 0.0}

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive"
]

SESSIONS = {}

# Jembatan otomatis google.script.run -> Flask /api/rpc/ untuk SEMUA halaman HTML (guru, siswa, absensi, erapor, bukuinduk, index)
GOOGLE_SCRIPT_RUN_POLYFILL = """
<script>
(function() {
  window.google = window.google || {};
  window.google.script = window.google.script || {};

  function buildRunner(successFn, failureFn, userObj) {
    var runner = {
      withSuccessHandler: function(cb) {
        return buildRunner(cb, failureFn, userObj);
      },
      withFailureHandler: function(cb) {
        return buildRunner(successFn, cb, userObj);
      },
      withUserObject: function(obj) {
        return buildRunner(successFn, failureFn, obj);
      }
    };

    return new Proxy(runner, {
      get: function(target, prop) {
        if (prop in target) return target[prop];
        if (typeof prop === 'symbol' || prop === 'then') return undefined;
        return function() {
          var args = Array.prototype.slice.call(arguments);
          fetch('/api/rpc/' + encodeURIComponent(String(prop)), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ args: args })
          })
          .then(function(res) { return res.json(); })
          .then(function(data) {
            if (data && data.error) {
              if (typeof failureFn === 'function') failureFn(new Error(data.error), userObj);
            } else {
              var payload = (data && data.result !== undefined) ? data.result : data;
              if (typeof successFn === 'function') successFn(payload, userObj);
            }
          })
          .catch(function(err) {
            if (typeof failureFn === 'function') failureFn(err, userObj);
            else console.error('RPC Error [' + String(prop) + ']:', err);
          });
        };
      }
    });
  }

  Object.defineProperty(window.google.script, 'run', {
    configurable: true,
    enumerable: true,
    get: function() {
      return buildRunner(null, null, null);
    }
  });
})();
</script>
"""

SHEET_HEADERS = {
    "Users": [
        "id", "username", "password", "fullName", "email", "role", "status",
        "classId", "gender", "religion", "birthPlace", "birthDate",
        "entryYear", "fatherName", "motherName", "address", "createdAt", "updatedAt"
    ],
    "Classes": ["id", "name", "homeroomTeacherId", "academicYear", "status", "createdAt"],
    "Subjects": ["id", "name", "code", "description", "status", "createdAt"],
    "TeacherMappings": ["id", "teacherId", "classId", "subjectId", "academicYear", "status", "createdAt"],
    "Materials": ["id", "title", "subjectId", "classId", "description", "contentUrl", "published", "createdBy", "createdAt"],
    "Assignments": ["id", "title", "subjectId", "classId", "description", "dueDate", "attachmentUrl", "status", "createdBy", "createdAt"],
    "Submissions": ["id", "assignmentId", "studentId", "content", "attachmentUrl", "fileUrl", "score", "feedback", "status", "submittedAt", "gradedAt", "gradedBy"],
    "Quizzes": ["id", "title", "subjectId", "classId", "description", "startAt", "endAt", "durationMinutes", "published", "createdBy", "createdAt"],
    "QuizQuestions": ["id", "quizId", "type", "question", "options", "answer", "points", "order", "createdAt"],
    "BankSoal": ["id", "quizId", "type", "question", "options", "answer", "points", "order", "createdAt"],
    "QuizSubmissions": ["id", "quizId", "studentId", "answers", "score", "maxScore", "submittedAt"],
    "QuizAttempts": ["id", "quizId", "studentId", "answers", "score", "maxScore", "status", "startedAt", "submittedAt"],
    "AssignmentSubmissions": ["id", "assignmentId", "studentId", "content", "attachmentUrl", "score", "feedback", "submittedAt"],
    "Majors": ["id", "name", "code", "description", "status", "createdAt"],
    "Attendance": ["id", "date", "classId", "subjectId", "studentId", "status", "note", "createdBy", "createdByName", "updatedAt"],
    "Grades": ["id", "classId", "subjectId", "studentId", "score", "maxScore", "notes", "createdBy", "updatedAt"],
    "Erapor": [
        "id", "studentId", "classId", "subjectId", "academicYear", "semester",
        "finalScore", "predicate", "description", "updatedAt"
    ],
    "EraporNotes": [
        "id", "studentId", "classId", "academicYear", "semester",
        "pramukaPredikat", "pramukaDesc", "volyPredikat", "volyDesc", "homeroomNote", "updatedAt"
    ],
    "Settings": ["key", "value", "updatedAt"],
    "Data_PPDB": [
        "Timestamp", "No_Pendaftaran", "Nama_Lengkap", "NISN", "Jenis_Kelamin",
        "Tempat_Lahir", "Tanggal_Lahir", "Asal_Sekolah", "Jalur_Pendaftaran",
        "Alamat_Lengkap", "Nama_Ayah", "Nama_Ibu", "File_Ijazah", "File_KK",
        "File_KTP_Ortu", "Status"
    ]
}


def now_wib_iso():
    wib = timezone(timedelta(hours=7))
    return datetime.now(wib).strftime("%Y-%m-%d %H:%M:%S")


def today_wib_ymd():
    wib = timezone(timedelta(hours=7))
    return datetime.now(wib).strftime("%Y-%m-%d")


def hash_password(raw_pass):
    return hashlib.sha256(str(raw_pass).encode("utf-8")).hexdigest()


def verify_password(input_pass, stored_pass):
    inp = str(input_pass or "").strip()
    sto = str(stored_pass or "").strip()
    if not inp or not sto:
        return False
    return inp == sto or hash_password(inp) == sto


def get_credentials():
    return Credentials.from_service_account_file(CREDENTIALS_FILE, scopes=SCOPES)


def get_spreadsheet(force_refresh=False):
    now = time.time()
    if (
        not force_refresh
        and SPREADSHEET_HANDLE_CACHE["ss"] is not None
        and (now - SPREADSHEET_HANDLE_CACHE["ts"]) < 300
    ):
        return SPREADSHEET_HANDLE_CACHE["ss"]

    client = gspread.authorize(get_credentials())
    ss = client.open_by_key(SPREADSHEET_ID)
    SPREADSHEET_HANDLE_CACHE["client"] = client
    SPREADSHEET_HANDLE_CACHE["ss"] = ss
    SPREADSHEET_HANDLE_CACHE["ts"] = now
    return ss


def get_drive_service():
    return build("drive", "v3", credentials=get_credentials(), cache_discovery=False)


def get_or_create_drive_ppdb_folder(drive_service):
    if DRIVE_PPDB_FOLDER_ID:
        return DRIVE_PPDB_FOLDER_ID

    query = (
        f"name = '{DRIVE_PPDB_FOLDER_NAME}' and "
        "mimeType = 'application/vnd.google-apps.folder' and trashed = false"
    )
    res = drive_service.files().list(q=query, spaces="drive", fields="files(id, name)").execute()
    files = res.get("files", [])
    if files:
        return files[0]["id"]

    folder_meta = {
        "name": DRIVE_PPDB_FOLDER_NAME,
        "mimeType": "application/vnd.google-apps.folder"
    }
    created = drive_service.files().create(body=folder_meta, fields="id").execute()
    folder_id = created.get("id")

    try:
        drive_service.permissions().create(
            fileId=folder_id,
            body={"type": "anyone", "role": "reader"}
        ).execute()
    except Exception:
        pass

    return folder_id


def get_or_create_worksheet(ss, sheet_name):
    try:
        ws = ss.worksheet(sheet_name)
    except gspread.WorksheetNotFound:
        headers = SHEET_HEADERS.get(sheet_name, ["id"])
        ws = ss.add_worksheet(title=sheet_name, rows=1000, cols=max(len(headers) + 10, 35))
        ws.append_row(headers)
    return ws


def read_sheet_records(ss, sheet_name):
    ws = get_or_create_worksheet(ss, sheet_name)
    all_values = ws.get_all_values()
    if not all_values:
        headers = SHEET_HEADERS.get(sheet_name, [])
        if headers:
            ws.append_row(headers)
        return [], headers, ws

    headers = [h.strip() for h in all_values[0]]
    records = []
    for row_idx, row in enumerate(all_values[1:], start=2):
        if not any(cell.strip() for cell in row):
            continue
        item = {"_row": row_idx}
        for col_idx, h in enumerate(headers):
            if h:
                item[h] = row[col_idx] if col_idx < len(row) else ""
        records.append(item)
    return records, headers, ws


def read_sheet_cached(ss, sheet_name, ttl=CACHE_TTL_SECONDS, force_refresh=False):
    now = time.time()
    cache_key = f"{SPREADSHEET_ID}:{sheet_name}"
    if not force_refresh:
        cached = SHEET_CACHE.get(cache_key)
        if cached and (now - cached["ts"]) < ttl:
            return cached["records"], cached["headers"], cached["ws"]

    records, headers, ws = read_sheet_records(ss, sheet_name)
    SHEET_CACHE[cache_key] = {
        "ts": now,
        "records": records,
        "headers": headers,
        "ws": ws
    }
    return records, headers, ws


def invalidate_sheet_cache(sheet_name=None):
    if not sheet_name:
        SHEET_CACHE.clear()
        return
    suffix = f":{sheet_name}"
    for k in [key for key in SHEET_CACHE if key.endswith(suffix)]:
        SHEET_CACHE.pop(k, None)


def sanitize_user(user_row):
    return {k: v for k, v in user_row.items() if k not in ("password", "passwordHash", "_row")}


def get_session_user(token):
    if not token:
        return None
    return SESSIONS.get(str(token).strip())


# ================= HELPER PEMBATASAN MAPEL GURU =================
def get_teacher_allowed_subject_ids(ss, user):
    if not user:
        return set()
    role = str(user.get("role") or "").strip().lower()
    if role in ("admin", "principal", "superadmin"):
        return None
    if role != "teacher":
        return set()

    user_id = str(user.get("id") or "").strip()
    username = str(user.get("username") or "").strip().lower()
    mappings, _, _ = read_sheet_cached(ss, "TeacherMappings")

    allowed = set()
    for m in mappings:
        if str(m.get("status") or "active").strip().lower() == "inactive":
            continue
        m_tid = str(m.get("teacherId") or "").strip()
        m_uname = str(m.get("teacherUsername") or m.get("username") or "").strip().lower()
        if (user_id and m_tid == user_id) or (username and m_uname == username):
            sid = str(m.get("subjectId") or "").strip()
            if sid:
                allowed.add(sid)
    return allowed


def get_teacher_mapped_pairs(ss, user):
    if not user:
        return []
    user_id = str(user.get("id") or "").strip()
    username = str(user.get("username") or "").strip().lower()
    mappings, _, _ = read_sheet_cached(ss, "TeacherMappings")

    pairs = []
    for m in mappings:
        if str(m.get("status") or "active").strip().lower() == "inactive":
            continue
        m_tid = str(m.get("teacherId") or "").strip()
        m_uname = str(m.get("teacherUsername") or m.get("username") or "").strip().lower()
        if (user_id and m_tid == user_id) or (username and m_uname == username):
            pairs.append({
                "classId": str(m.get("classId") or "").strip(),
                "subjectId": str(m.get("subjectId") or "").strip()
            })
    return pairs


def is_subject_allowed_for_user(ss, user, subject_id, allow_empty_subject=False):
    allowed = get_teacher_allowed_subject_ids(ss, user)
    if allowed is None:
        return True
    sid = str(subject_id or "").strip()
    if not sid:
        return bool(allow_empty_subject)
    return sid in allowed


def ensure_default_admin(ss):
    users, headers, ws = read_sheet_cached(ss, "Users")
    if not users:
        pw_col = "passwordHash" if "passwordHash" in headers else "password"
        admin_row = {
            "id": "usr_admin_01",
            "username": "admin",
            pw_col: hash_password("admin123"),
            "fullName": "Administrator LMS LISABEL",
            "email": "admin@smpn5satapbelimbing.sch.id",
            "role": "admin",
            "status": "active",
            "createdAt": now_wib_iso(),
            "updatedAt": now_wib_iso()
        }
        ws.append_row([admin_row.get(h, "") for h in headers])
        invalidate_sheet_cache("Users")


def safe_update_header(ws, headers, new_key):
    if new_key in headers:
        return
    headers.append(new_key)
    col_idx = len(headers)
    if col_idx > ws.col_count:
        ws.add_cols(col_idx - ws.col_count)
    ws.update_cell(1, col_idx, new_key)


def compute_predicate_from_score(score_val):
    try:
        num = float(str(score_val).replace(",", ".").strip())
    except Exception:
        return ""
    if num >= 90:
        return "A"
    if num >= 80:
        return "B"
    if num >= 70:
        return "C"
    return "D"


def save_ppdb_base64_file(file_obj, prefix, reg_no, student_name, base_url):
    if not file_obj:
        return ""
    if isinstance(file_obj, str):
        return file_obj
    if not isinstance(file_obj, dict):
        return ""

    raw_data = str(file_obj.get("data") or file_obj.get("base64") or file_obj.get("content") or "").strip()
    orig_name = str(file_obj.get("name") or file_obj.get("fileName") or f"{prefix}.pdf").strip()
    mime_type = str(file_obj.get("mimeType") or file_obj.get("type") or "").strip()

    if not raw_data:
        return orig_name

    if "," in raw_data:
        header_part, raw_data = raw_data.split(",", 1)
        if not mime_type and ":" in header_part and ";" in header_part:
            mime_type = header_part.split(":", 1)[1].split(";", 1)[0]

    ext = os.path.splitext(orig_name)[1].lower() or ".pdf"
    if not mime_type:
        mime_type = mimetypes.guess_type(orig_name)[0] or "application/pdf"

    safe_reg = "".join(c for c in reg_no if c.isalnum() or c in ("-", "_"))
    safe_student = "".join(c for c in student_name if c.isalnum() or c in (" ", "-", "_")).strip().replace(" ", "_")[:30]
    filename = f"{safe_reg}_{safe_student}_{prefix}{ext}" if safe_student else f"{safe_reg}_{prefix}{ext}"

    try:
        file_bytes = base64.b64decode(raw_data)
    except Exception:
        return orig_name

    filepath = os.path.join(UPLOAD_PPDB_DIR, filename)
    try:
        with open(filepath, "wb") as f:
            f.write(file_bytes)
    except Exception:
        pass

    try:
        drive_service = get_drive_service()
        folder_id = get_or_create_drive_ppdb_folder(drive_service)

        file_metadata = {
            "name": filename,
            "parents": [folder_id]
        }
        media = MediaIoBaseUpload(io.BytesIO(file_bytes), mimetype=mime_type, resumable=False)
        uploaded = drive_service.files().create(
            body=file_metadata,
            media_body=media,
            fields="id, webViewLink",
            supportsAllDrives=True
        ).execute()

        file_id = uploaded.get("id")
        if file_id:
            try:
                drive_service.permissions().create(
                    fileId=file_id,
                    body={"type": "anyone", "role": "reader"},
                    supportsAllDrives=True
                ).execute()
            except Exception:
                pass

        return uploaded.get("webViewLink") or f"https://drive.google.com/file/d/{file_id}/view"
    except Exception:
        return f"{base_url}/uploads/ppdb/{filename}"


def enrich_ppdb_record(rec):
    reg = (
        rec.get("No_Pendaftaran")
        or rec.get("noDaftar")
        or rec.get("noPendaftaran")
        or rec.get("nomorPendaftaran")
        or rec.get("no_pendaftaran")
        or ""
    )
    nama = rec.get("Nama_Lengkap") or rec.get("nama") or rec.get("namaLengkap") or ""
    nisn = rec.get("NISN") or rec.get("nisn") or ""
    jk = rec.get("Jenis_Kelamin") or rec.get("jk") or rec.get("jenisKelamin") or ""
    tempat_lahir = rec.get("Tempat_Lahir") or rec.get("tempatLahir") or ""
    tanggal_lahir = rec.get("Tanggal_Lahir") or rec.get("tanggalLahir") or ""
    asal_sekolah = rec.get("Asal_Sekolah") or rec.get("asalSekolah") or ""
    jalur = rec.get("Jalur_Pendaftaran") or rec.get("jalur") or rec.get("jalurPendaftaran") or ""
    alamat = rec.get("Alamat_Lengkap") or rec.get("alamat") or rec.get("alamatSiswa") or ""
    nama_ayah = rec.get("Nama_Ayah") or rec.get("namaAyah") or ""
    nama_ibu = rec.get("Nama_Ibu") or rec.get("namaIbu") or ""
    ijazah = rec.get("File_Ijazah") or rec.get("linkIjazah") or rec.get("fileIjazah") or ""
    kk = rec.get("File_KK") or rec.get("linkKk") or rec.get("fileKk") or ""
    ktp = rec.get("File_KTP_Ortu") or rec.get("linkKtpOrtu") or rec.get("fileKtpOrtu") or ""
    status = rec.get("Status") or rec.get("status") or "Menunggu Verifikasi"

    enriched = dict(rec)
    enriched["id"] = reg
    enriched["nomor"] = reg
    enriched["noDaftar"] = reg
    enriched["noPendaftaran"] = reg
    enriched["nomorPendaftaran"] = reg
    enriched["No_Pendaftaran"] = reg
    enriched["registrationNo"] = reg
    enriched["registrationNumber"] = reg
    enriched["regNo"] = reg
    enriched["regNumber"] = reg
    enriched["nama"] = nama
    enriched["namaLengkap"] = nama
    enriched["nisn"] = nisn
    enriched["jk"] = jk
    enriched["jenisKelamin"] = jk
    enriched["tempatLahir"] = tempat_lahir
    enriched["tanggalLahir"] = tanggal_lahir
    enriched["asalSekolah"] = asal_sekolah
    enriched["jalur"] = jalur
    enriched["jalurPendaftaran"] = jalur
    enriched["alamat"] = alamat
    enriched["alamatSiswa"] = alamat
    enriched["namaAyah"] = nama_ayah
    enriched["namaIbu"] = nama_ibu
    enriched["linkIjazah"] = ijazah
    enriched["fileIjazah"] = ijazah
    enriched["linkKk"] = kk
    enriched["fileKk"] = kk
    enriched["linkKtpOrtu"] = ktp
    enriched["fileKtpOrtu"] = ktp
    enriched["status"] = status
    return enriched, reg


def render_with_polyfill(template_name):
    template_path = os.path.join(app.template_folder or "templates", template_name)
    if not os.path.exists(template_path):
        template_name = "index.html"

    html_output = render_template(template_name)

    if "<head>" in html_output:
        html_output = html_output.replace("<head>", "<head>" + GOOGLE_SCRIPT_RUN_POLYFILL, 1)
    elif "<script>" in html_output:
        html_output = html_output.replace("<script>", GOOGLE_SCRIPT_RUN_POLYFILL + "<script>", 1)
    else:
        html_output = GOOGLE_SCRIPT_RUN_POLYFILL + html_output

    return html_output


# ================= ROUTING HALAMAN HTML & INJEKSI JEMBATAN OTOMATIS =================
@app.route("/")
def index():
    page = request.args.get("page", "").strip().lower()
    template_map = {
        "guru": "guru.html",
        "siswa": "siswa.html",
        "absensi": "absensi.html",
        "erapor": "erapor.html",
        "ppdb": "ppdb.html",
        "bukuinduk": "bukuinduk.html",
        "perlengkapan-erapor": "perlengkapan_erapor.html"
    }
    target_template = template_map.get(page, "index.html")
    return render_with_polyfill(target_template)

@app.route('/perlengkapan-erapor')
@app.route("/perlengkapan_erapor.html")
def perlengkapan_erapor_page():
    return render_with_polyfill("perlengkapan_erapor.html")

@app.route("/bukuinduk")
@app.route("/bukuinduk.html")
def buku_induk_page():
    return render_with_polyfill("bukuinduk.html")


@app.route("/uploads/ppdb/<path:filename>")
def serve_ppdb_upload(filename):
    return send_from_directory(UPLOAD_PPDB_DIR, filename)


# ================= ENDPOINT LOGIN LANGSUNG =================
@app.route("/api/login", methods=["POST"])
def api_login():
    data = request.get_json(silent=True) or {}
    username = str(data.get("username", "")).strip()
    password = str(data.get("password", "")).strip()

    if not username or not password:
        return jsonify({"ok": False, "message": "Username dan kata sandi wajib diisi."})

    try:
        ss = get_spreadsheet()
        ensure_default_admin(ss)
        users, _, _ = read_sheet_cached(ss, "Users")

        matched = None
        for u in users:
            if str(u.get("username", "")).strip().lower() == username.lower():
                matched = u
                break

        if not matched:
            return jsonify({"ok": False, "message": "Akun tidak ditemukan."})

        if str(matched.get("status", "active")).strip().lower() == "inactive":
            return jsonify({"ok": False, "message": "Akun Anda dinonaktifkan. Hubungi Administrator."})

        stored_pw = matched.get("password") or matched.get("passwordHash") or ""
        if not verify_password(password, stored_pw):
            return jsonify({"ok": False, "message": "Kata sandi salah."})

        token = str(uuid.uuid4())
        user_clean = sanitize_user(matched)
        SESSIONS[token] = user_clean
        base_url = request.host_url.rstrip("/")

        return jsonify({
            "ok": True,
            "token": token,
            "user": user_clean,
            "baseUrl": base_url
        })
    except Exception as e:
        return jsonify({"ok": False, "message": f"Gagal memproses login: {str(e)}"}), 500


# ================= JEMBATAN RPC (PENGGANTI google.script.run) =================
@app.route("/api/rpc/<func_name>", methods=["POST"])
def rpc_handler(func_name):
    body = request.get_json(silent=True) or {}
    args = body.get("args", [])
    base_url = request.host_url.rstrip("/")
    fn_lower = func_name.strip().lower()

    try:
        if func_name == "getAppUrl":
            return jsonify(base_url)

        if func_name in ("getCurrentUser", "getPortalBootstrap"):
            token = args[0] if len(args) > 0 else ""
            user = get_session_user(token)
            if not user:
                return jsonify({"ok": False, "message": "Sesi tidak valid atau telah berakhir. Silakan login kembali."})

            ss = get_spreadsheet()
            classes, _, _ = read_sheet_cached(ss, "Classes")
            subjects, _, _ = read_sheet_cached(ss, "Subjects")
            settings, _, _ = read_sheet_cached(ss, "Settings")

            class_obj = next((c for c in classes if str(c.get("id")) == str(user.get("classId"))), {})
            user_with_class = dict(user)
            user_with_class["className"] = class_obj.get("name", "-")

            allowed_subjs = get_teacher_allowed_subject_ids(ss, user)
            visible_subjects = [
                {k: v for k, v in s.items() if k != "_row"}
                for s in subjects
                if s.get("status") != "inactive"
                and (allowed_subjs is None or str(s.get("id") or "").strip() in allowed_subjs)
            ]

            mapped_pairs = get_teacher_mapped_pairs(ss, user) if str(user.get("role") or "").lower() == "teacher" else []
            if allowed_subjs is not None:
                user_with_class["allowedSubjectIds"] = sorted(list(allowed_subjs))
                user_with_class["mappedPairs"] = mapped_pairs

            return jsonify({
                "ok": True,
                "user": user_with_class,
                "baseUrl": base_url,
                "appUrl": base_url,
                "classes": [
                    {k: v for k, v in c.items() if k != "_row"}
                    for c in classes if c.get("status") != "inactive"
                ],
                "subjects": visible_subjects,
                "allowedSubjectIds": sorted(list(allowed_subjs)) if allowed_subjs is not None else None,
                "mappedPairs": mapped_pairs,
                "settings": [{"key": r.get("key", ""), "value": r.get("value", "")} for r in settings]
            })

        if func_name == "logoutUser":
            token = args[0] if len(args) > 0 else ""
            SESSIONS.pop(str(token).strip(), None)
            return jsonify({"ok": True})

        if func_name == "apiRequest":
            token = args[0] if len(args) > 0 else ""
            action = args[1] if len(args) > 1 else ""
            payload = args[2] if len(args) > 2 else {}
            result = handle_api_request(token, action, payload or {})
            return jsonify(result)

        # ================= MODUL PPDB ONLINE =================
        if fn_lower in (
            "simpanpendaftaranppdb", "submitppdbregistration", "submitppdb",
            "daftarppdb", "simpanppdb", "registerppdb"
        ):
            payload = args[0] if len(args) > 0 and isinstance(args[0], dict) else {}
            ss = get_spreadsheet()
            rows, headers, ws = read_sheet_cached(ss, "Data_PPDB")

            nisn_input = str(payload.get("nisn") or "").strip()
            if nisn_input:
                dup = next(
                    (r for r in rows if str(r.get("NISN") or r.get("nisn") or "").strip() == nisn_input),
                    None
                )
                if dup:
                    existing_no = dup.get("No_Pendaftaran") or dup.get("noPendaftaran") or dup.get("noDaftar") or ""
                    return jsonify({
                        "ok": False,
                        "message": f"NISN {nisn_input} sudah terdaftar dengan nomor {existing_no}."
                    })

            reg_no = f"PPDB-{datetime.now().year}-{len(rows) + 1:04d}"
            student_name = str(
                payload.get("nama") or payload.get("namaLengkap") or payload.get("namaSiswa") or ""
            ).strip().upper()
            waktu_daftar = now_wib_iso()
            jk_val = str(payload.get("jk") or payload.get("jenisKelamin") or "").strip()
            jalur_val = str(payload.get("jalur") or payload.get("jalurPendaftaran") or "Zonasi").strip()
            tempat_val = str(payload.get("tempatLahir") or "").strip()
            tgl_lahir_val = str(payload.get("tanggalLahir") or "").strip()
            asal_val = str(payload.get("asalSekolah") or "").strip()
            alamat_val = str(payload.get("alamat") or payload.get("alamatSiswa") or payload.get("alamatLengkap") or "").strip()
            ayah_val = str(payload.get("namaAyah") or "").strip()
            ibu_val = str(payload.get("namaIbu") or "").strip()

            ijazah_url = save_ppdb_base64_file(
                payload.get("fileIjazah") or payload.get("ijazahFile") or payload.get("berkasIjazah"),
                "IJAZAH", reg_no, student_name, base_url
            ) or str(payload.get("fileIjazahName") or "")

            kk_url = save_ppdb_base64_file(
                payload.get("fileKk") or payload.get("kkFile") or payload.get("berkasKk"),
                "KK", reg_no, student_name, base_url
            ) or str(payload.get("fileKkName") or "")

            ktp_url = save_ppdb_base64_file(
                payload.get("fileKtpOrtu") or payload.get("ktpFile") or payload.get("berkasKtp"),
                "KTP_ORTU", reg_no, student_name, base_url
            ) or str(payload.get("fileKtpOrtuName") or "")

            extra_cols = ["Nama_Ayah", "Nama_Ibu", "File_Ijazah", "File_KK", "File_KTP_Ortu", "Status"]
            for col in extra_cols:
                if col not in headers and col.lower() not in [h.lower() for h in headers]:
                    safe_update_header(ws, headers, col)

            value_map = {
                "Timestamp": waktu_daftar,
                "tanggalDaftar": waktu_daftar,
                "No_Pendaftaran": reg_no,
                "noPendaftaran": reg_no,
                "noDaftar": reg_no,
                "Nama_Lengkap": student_name,
                "namaLengkap": student_name,
                "nama": student_name,
                "NISN": nisn_input,
                "nisn": nisn_input,
                "Jenis_Kelamin": jk_val,
                "jenisKelamin": jk_val,
                "jk": jk_val,
                "Tempat_Lahir": tempat_val,
                "tempatLahir": tempat_val,
                "Tanggal_Lahir": tgl_lahir_val,
                "tanggalLahir": tgl_lahir_val,
                "Asal_Sekolah": asal_val,
                "asalSekolah": asal_val,
                "Jalur_Pendaftaran": jalur_val,
                "jalurPendaftaran": jalur_val,
                "jalur": jalur_val,
                "Alamat_Lengkap": alamat_val,
                "alamatSiswa": alamat_val,
                "alamat": alamat_val,
                "Nama_Ayah": ayah_val,
                "namaAyah": ayah_val,
                "Nama_Ibu": ibu_val,
                "namaIbu": ibu_val,
                "File_Ijazah": ijazah_url,
                "fileIjazah": ijazah_url,
                "File_KK": kk_url,
                "fileKk": kk_url,
                "File_KTP_Ortu": ktp_url,
                "fileKtpOrtu": ktp_url,
                "Status": "Menunggu Verifikasi",
                "status": "Menunggu Verifikasi"
            }

            next_row_num = len(rows) + 2
            row_to_write = [value_map.get(h, "") for h in headers]
            ws.update(f"A{next_row_num}", [row_to_write], value_input_option="USER_ENTERED")
            invalidate_sheet_cache("Data_PPDB")

            enriched_row, _ = enrich_ppdb_record(value_map)

            return jsonify({
                "ok": True,
                "success": True,
                "status": "sukses",
                "message": "Pendaftaran PPDB berhasil disimpan.",
                "pesan": "Pendaftaran PPDB berhasil disimpan.",
                "id": reg_no,
                "nomor": reg_no,
                "noDaftar": reg_no,
                "noPendaftaran": reg_no,
                "nomorPendaftaran": reg_no,
                "No_Pendaftaran": reg_no,
                "record": enriched_row,
                "data": enriched_row
            })

        if fn_lower in (
            "getppdbregistrations", "getppdblist", "getdaftarppdb",
            "getdaftarpendaftarppdb", "getpublicppdblist", "getdatapendaftarppdb"
        ):
            ss = get_spreadsheet()
            rows, _, _ = read_sheet_cached(ss, "Data_PPDB")
            clean_rows = []
            for r in rows:
                item = {k: v for k, v in r.items() if k != "_row"}
                enriched_item, _ = enrich_ppdb_record(item)
                clean_rows.append(enriched_item)
            clean_rows.reverse()
            return jsonify(clean_rows)

        if fn_lower in (
            "getppdbbyregistrationno", "findppdbregistration", "cekbuktippdb",
            "caripendaftaranppdb", "getbuktippdb", "caribuktippdb"
        ):
            query_val = str(args[0] if len(args) > 0 else "").strip().lower()
            if not query_val:
                return jsonify({"ok": False, "message": "Masukkan Nomor Pendaftaran atau NISN."})

            ss = get_spreadsheet()
            rows, _, _ = read_sheet_cached(ss, "Data_PPDB")
            found = next(
                ({k: v for k, v in r.items() if k != "_row"} for r in rows
                 if str(r.get("No_Pendaftaran") or r.get("noPendaftaran") or r.get("noDaftar") or "").strip().lower() == query_val
                 or str(r.get("NISN") or r.get("nisn") or "").strip().lower() == query_val),
                None
            )
            if not found:
                return jsonify({"ok": False, "message": "Data pendaftaran tidak ditemukan."})

            enriched_found, reg = enrich_ppdb_record(found)
            return jsonify({
                "ok": True,
                "success": True,
                "id": reg,
                "nomor": reg,
                "noDaftar": reg,
                "noPendaftaran": reg,
                "nomorPendaftaran": reg,
                "No_Pendaftaran": reg,
                "record": enriched_found,
                "data": enriched_found
            })

        if fn_lower in ("updatestatusppdb", "verifikasippdb", "ubahstatusppdb"):
            no_daftar = str(args[0] if len(args) > 0 else "").strip()
            status_baru = str(args[1] if len(args) > 1 else "").strip()

            if not no_daftar or not status_baru:
                return jsonify({"ok": False, "message": "Nomor pendaftaran dan status baru wajib diisi."})

            ss = get_spreadsheet()
            rows, headers, ws = read_sheet_cached(ss, "Data_PPDB")

            target = next(
                (r for r in rows
                 if str(r.get("No_Pendaftaran") or r.get("noPendaftaran") or r.get("noDaftar") or "").strip().lower() == no_daftar.lower()),
                None
            )
            if not target:
                return jsonify({"ok": False, "message": f"Data dengan nomor {no_daftar} tidak ditemukan."})

            status_col_name = "Status" if "Status" in headers else ("status" if "status" in headers else None)
            if not status_col_name:
                safe_update_header(ws, headers, "Status")
                status_col_name = "Status"

            col_idx = headers.index(status_col_name) + 1
            ws.update_cell(target["_row"], col_idx, status_baru)
            invalidate_sheet_cache("Data_PPDB")

            return jsonify({
                "ok": True,
                "message": f"Status {no_daftar} berhasil diperbarui menjadi '{status_baru}'."
            })

        return jsonify({"ok": False, "message": f"Fungsi RPC '{func_name}' tidak dikenal."})
    except Exception as e:
        return jsonify({"ok": False, "message": str(e)})


# ================= HANDLER UTAMA apiRequest =================
def handle_api_request(token, action, payload):
    user = get_session_user(token)
    if not user:
        return {"ok": False, "code": "SESSION_EXPIRED", "message": "Sesi Anda telah berakhir. Silakan login kembali."}

    ss = get_spreadsheet()
    action_lower = str(action or "").strip().lower()
    user_role = str(user.get("role") or "").strip().lower()
    allowed_subjs = get_teacher_allowed_subject_ids(ss, user)

    def resolve_quiz_subject_id(q_id):
        if not q_id:
            return ""
        q_rows, _, _ = read_sheet_cached(ss, "Quizzes")
        q_match = next((q for q in q_rows if str(q.get("id") or "").strip() == str(q_id).strip()), None)
        return str(q_match.get("subjectId") or "").strip() if q_match else ""

    # ================= MONITORING AKTIVITAS GURU (PORTAL ADMIN) =================
    if action_lower in ("getteacheractivitymonitoring", "getteacheractivities", "monitoraktivitasguru"):
        if user_role not in ("admin", "principal", "superadmin"):
            return {"ok": False, "message": "Akses ditolak: menu monitoring aktivitas guru khusus Admin/Kepala Sekolah."}

        academic_year = str(payload.get("academicYear") or "").strip()
        semester = str(payload.get("semester") or "").strip()
        filter_status = str(payload.get("statusFilter") or "all").strip().lower()

        users, _, _ = read_sheet_cached(ss, "Users")
        classes, _, _ = read_sheet_cached(ss, "Classes")
        subjects, _, _ = read_sheet_cached(ss, "Subjects")
        mappings, _, _ = read_sheet_cached(ss, "TeacherMappings")
        erapor_rows, _, _ = read_sheet_cached(ss, "Erapor")
        quizzes, _, _ = read_sheet_cached(ss, "Quizzes")
        quiz_questions, _, _ = read_sheet_cached(ss, "QuizQuestions")
        bank_soal, _, _ = read_sheet_cached(ss, "BankSoal")
        attendance, _, _ = read_sheet_cached(ss, "Attendance")
        materials, _, _ = read_sheet_cached(ss, "Materials")
        assignments, _, _ = read_sheet_cached(ss, "Assignments")

        classes_map = {str(c.get("id") or "").strip(): c.get("name", "-") for c in classes}
        subjects_map = {str(s.get("id") or "").strip(): s.get("name", "-") for s in subjects}

        teachers = [
            u for u in users
            if str(u.get("role") or "").strip().lower() in ("teacher", "principal")
            and str(u.get("status") or "active").strip().lower() != "inactive"
        ]
        teachers.sort(key=lambda x: str(x.get("fullName") or "").lower())

        q_count_by_quiz = {}
        for q_item in (quiz_questions + bank_soal):
            qid = str(q_item.get("quizId") or "").strip()
            if qid:
                q_count_by_quiz[qid] = q_count_by_quiz.get(qid, 0) + 1

        students_by_class = {}
        for u in users:
            if str(u.get("role") or "").strip().lower() == "student" and str(u.get("status") or "active").strip().lower() != "inactive":
                cid = str(u.get("classId") or "").strip()
                if cid:
                    students_by_class[cid] = students_by_class.get(cid, 0) + 1

        erapor_filled_map = {}
        for er in erapor_rows:
            if academic_year and str(er.get("academicYear") or "").strip() != academic_year:
                continue
            if semester and str(er.get("semester") or "").strip() != semester:
                continue
            val_score = str(er.get("finalScore") or "").strip()
            val_pred = str(er.get("predicate") or "").strip()
            if not val_score and not val_pred:
                continue
            cid = str(er.get("classId") or "").strip()
            sid = str(er.get("studentId") or "").strip()
            subid = str(er.get("subjectId") or "").strip()
            if cid and subid and sid:
                erapor_filled_map.setdefault((cid, subid), set()).add(sid)

        rows_out = []
        done_erapor_count = 0
        pending_erapor_count = 0
        total_quizzes_all = 0
        total_attendance_all = 0

        for t in teachers:
            tid = str(t.get("id") or "").strip()
            t_name = t.get("fullName") or t.get("username") or "-"

            t_maps = [
                m for m in mappings
                if str(m.get("teacherId") or "").strip() == tid
                and str(m.get("status") or "active").strip().lower() != "inactive"
            ]

            mapped_subj_ids = sorted(list({str(m.get("subjectId") or "").strip() for m in t_maps if str(m.get("subjectId") or "").strip()}))
            mapped_class_ids = sorted(list({str(m.get("classId") or "").strip() for m in t_maps if str(m.get("classId") or "").strip()}))

            subj_names = [subjects_map.get(sid, sid) for sid in mapped_subj_ids]
            class_names = [classes_map.get(cid, cid) for cid in mapped_class_ids]

            erapor_details = []
            filled_pairs = 0
            total_pairs = len(t_maps)

            for m in t_maps:
                cid = str(m.get("classId") or "").strip()
                subid = str(m.get("subjectId") or "").strip()
                stu_total = students_by_class.get(cid, 0)
                filled_stu_set = erapor_filled_map.get((cid, subid), set())
                filled_cnt = len(filled_stu_set)
                is_pair_done = filled_cnt > 0 and (stu_total == 0 or filled_cnt >= stu_total)
                if is_pair_done:
                    filled_pairs += 1
                erapor_details.append({
                    "classId": cid,
                    "className": classes_map.get(cid, "-"),
                    "subjectId": subid,
                    "subjectName": subjects_map.get(subid, "-"),
                    "filledCount": filled_cnt,
                    "studentCount": stu_total,
                    "completed": is_pair_done
                })

            if total_pairs == 0:
                erapor_status = "Belum Dipetakan"
                is_erapor_done = False
            elif filled_pairs == total_pairs:
                erapor_status = "Sudah Mengisi"
                is_erapor_done = True
            elif filled_pairs > 0:
                erapor_status = f"Sebagian ({filled_pairs}/{total_pairs})"
                is_erapor_done = False
            else:
                erapor_status = "Belum Mengisi"
                is_erapor_done = False

            if is_erapor_done:
                done_erapor_count += 1
            else:
                pending_erapor_count += 1

            t_quizzes = [
                qz for qz in quizzes
                if str(qz.get("createdBy") or "").strip() == tid
                or (mapped_subj_ids and str(qz.get("subjectId") or "").strip() in mapped_subj_ids and not str(qz.get("createdBy") or "").strip())
            ]
            quiz_count = len(t_quizzes)
            questions_count = sum(q_count_by_quiz.get(str(qz.get("id") or "").strip(), 0) for qz in t_quizzes)
            total_quizzes_all += quiz_count

            t_att_rows = [
                a for a in attendance
                if str(a.get("createdBy") or "").strip() == tid
                or (mapped_subj_ids and str(a.get("subjectId") or "").strip() in mapped_subj_ids and not str(a.get("createdBy") or "").strip())
            ]
            att_sessions = {
                (str(a.get("date") or "").strip()[:10], str(a.get("classId") or "").strip(), str(a.get("subjectId") or "").strip())
                for a in t_att_rows
            }
            att_session_count = len(att_sessions)
            att_record_count = len(t_att_rows)
            total_attendance_all += att_session_count

            t_materials = [mt for mt in materials if str(mt.get("createdBy") or "").strip() == tid]
            t_assignments = [ag for ag in assignments if str(ag.get("createdBy") or "").strip() == tid]
            mat_count = len(t_materials)
            asg_count = len(t_assignments)

            last_dates = []
            for item_list, field_name in [
                (t_quizzes, "createdAt"),
                (t_att_rows, "updatedAt"),
                (t_materials, "createdAt"),
                (t_assignments, "createdAt"),
            ]:
                for x in item_list:
                    dt_val = str(x.get(field_name) or "").strip()
                    if dt_val:
                        last_dates.append(dt_val)
            last_activity = max(last_dates) if last_dates else "-"

            if filter_status == "done" and not is_erapor_done:
                continue
            if filter_status == "pending" and is_erapor_done:
                continue

            rows_out.append({
                "teacherId": tid,
                "teacherName": t_name,
                "username": t.get("username", ""),
                "subjectsText": ", ".join(subj_names) if subj_names else "Belum ada mapel",
                "classesText": ", ".join(class_names) if class_names else "-",
                "eraporStatus": erapor_status,
                "eraporDone": is_erapor_done,
                "filledPairs": filled_pairs,
                "totalPairs": total_pairs,
                "eraporDetails": erapor_details,
                "quizCount": quiz_count,
                "questionsCount": questions_count,
                "attendanceSessions": att_session_count,
                "attendanceRecords": att_record_count,
                "materialsCount": mat_count,
                "assignmentsCount": asg_count,
                "lastActivity": last_activity
            })

        return {
            "ok": True,
            "data": {
                "academicYear": academic_year,
                "semester": semester,
                "summary": {
                    "totalTeachers": len(teachers),
                    "eraporDoneTeachers": done_erapor_count,
                    "eraporPendingTeachers": pending_erapor_count,
                    "totalQuizzes": total_quizzes_all,
                    "totalAttendanceSessions": total_attendance_all
                },
                "teachers": rows_out
            }
        }

    if action == "dashboard":
        users, _, _ = read_sheet_cached(ss, "Users")
        classes, _, _ = read_sheet_cached(ss, "Classes")
        materials, _, _ = read_sheet_cached(ss, "Materials")
        assignments, _, _ = read_sheet_cached(ss, "Assignments")
        quizzes, _, _ = read_sheet_cached(ss, "Quizzes")
        attendance, _, _ = read_sheet_cached(ss, "Attendance")

        teacher_count = sum(1 for u in users if u.get("role") in ("teacher", "principal", "admin") and u.get("status") != "inactive")
        student_count = sum(1 for u in users if u.get("role") == "student" and u.get("status") != "inactive")
        today_str = today_wib_ymd()
        today_att = sum(1 for a in attendance if str(a.get("date", "")).startswith(today_str))

        if allowed_subjs is not None:
            mat_cnt = sum(
                1 for m in materials
                if str(m.get("published")).lower() == "true"
                and str(m.get("subjectId") or "").strip() in allowed_subjs
            )
            asg_cnt = sum(
                1 for a in assignments
                if a.get("status") == "published"
                and str(a.get("subjectId") or "").strip() in allowed_subjs
            )
            qz_cnt = sum(
                1 for q in quizzes
                if str(q.get("published")).lower() == "true"
                and str(q.get("subjectId") or "").strip() in allowed_subjs
            )
        else:
            mat_cnt = sum(1 for m in materials if str(m.get("published")).lower() == "true")
            asg_cnt = sum(1 for a in assignments if a.get("status") == "published")
            qz_cnt = sum(1 for q in quizzes if str(q.get("published")).lower() == "true")

        return {
            "ok": True,
            "data": {
                "appName": "LMS LISABEL",
                "schoolName": "SMP Negeri 5 Satap Belimbing",
                "defaultStudentPassword": DEFAULT_STUDENT_PASSWORD,
                "teacherCount": teacher_count,
                "studentCount": student_count,
                "todayAttendance": today_att,
                "allowedSubjectIds": sorted(list(allowed_subjs)) if allowed_subjs is not None else None,
                "counts": {
                    "Classes": sum(1 for c in classes if c.get("status") != "inactive"),
                    "Materials": mat_cnt,
                    "Assignments": asg_cnt,
                    "Quizzes": qz_cnt
                }
            }
        }

    if action == "list":
        module = payload.get("module")
        if module not in SHEET_HEADERS:
            return {"ok": False, "message": f"Modul '{module}' tidak ditemukan."}

        rows, _, _ = read_sheet_cached(ss, module)
        role_group = payload.get("roleGroup")
        q = str(payload.get("q") or "").strip().lower()
        limit = int(payload.get("limit") or 1000)

        classes_map = {c["id"]: c.get("name", "") for c in read_sheet_cached(ss, "Classes")[0]} if module in ("Users", "TeacherMappings", "Materials", "Assignments", "Quizzes", "Attendance", "Grades", "Erapor", "EraporNotes") else {}
        subjects_map = {s["id"]: s.get("name", "") for s in read_sheet_cached(ss, "Subjects")[0]} if module in ("TeacherMappings", "Materials", "Assignments", "Quizzes", "Attendance", "Grades", "Erapor") else {}
        users_map = {u["id"]: u.get("fullName", "") for u in read_sheet_cached(ss, "Users")[0]} if module in ("Classes", "TeacherMappings", "Attendance", "Grades", "Erapor", "Submissions", "QuizSubmissions", "QuizAttempts", "AssignmentSubmissions") else {}
        assignments_map = {a["id"]: a.get("title", "") for a in read_sheet_cached(ss, "Assignments")[0]} if module in ("Submissions", "AssignmentSubmissions") else {}
        quizzes_subject_map = {qz["id"]: str(qz.get("subjectId") or "").strip() for qz in read_sheet_cached(ss, "Quizzes")[0]} if module in ("QuizQuestions", "BankSoal", "QuizSubmissions", "QuizAttempts") else {}

        filtered = []
        for r in rows:
            item = {k: v for k, v in r.items() if k not in ("password", "passwordHash", "_row")}

            if allowed_subjs is not None:
                if module in ("Materials", "Assignments", "Quizzes", "Grades", "Erapor", "TeacherMappings"):
                    if str(item.get("subjectId") or "").strip() not in allowed_subjs:
                        continue
                elif module in ("QuizQuestions", "BankSoal", "QuizSubmissions", "QuizAttempts"):
                    q_sid = quizzes_subject_map.get(str(item.get("quizId") or "").strip(), "")
                    if q_sid not in allowed_subjs:
                        continue
                elif module == "Attendance":
                    att_sid = str(item.get("subjectId") or "").strip()
                    if att_sid and att_sid not in allowed_subjs:
                        continue

            if module == "Users":
                r_role = str(item.get("role", "")).lower()
                if role_group == "staff" and r_role not in ("teacher", "principal", "admin"):
                    continue
                if role_group == "teacher" and r_role != "teacher":
                    continue
                if role_group == "student" and r_role != "student":
                    continue
                item["className"] = classes_map.get(item.get("classId"), "-")

            if module == "Classes":
                item["homeroomTeacherName"] = users_map.get(item.get("homeroomTeacherId"), "-")

            if module == "TeacherMappings":
                item["teacherName"] = users_map.get(item.get("teacherId"), "-")
                item["className"] = classes_map.get(item.get("classId"), "-")
                item["subjectName"] = subjects_map.get(item.get("subjectId"), "-")

            if module in ("Materials", "Assignments", "Quizzes"):
                item["className"] = classes_map.get(item.get("classId"), "-")
                item["subjectName"] = subjects_map.get(item.get("subjectId"), "-")

            if module in ("Attendance", "Grades", "Erapor"):
                item["className"] = classes_map.get(item.get("classId"), "-")
                item["subjectName"] = subjects_map.get(item.get("subjectId"), "Umum")
                item["studentName"] = users_map.get(item.get("studentId"), "-")

            if module in ("Submissions", "QuizSubmissions", "QuizAttempts", "AssignmentSubmissions"):
                item["studentName"] = users_map.get(item.get("studentId"), "-")
            if module in ("Submissions", "AssignmentSubmissions"):
                item["assignmentTitle"] = assignments_map.get(item.get("assignmentId"), "-")

            if q:
                haystack = " ".join(str(v) for v in item.values()).lower()
                if q not in haystack:
                    continue

            filtered.append(item)

        return {"ok": True, "data": filtered[:limit]}

    if action == "save":
        module = payload.get("module")
        record = payload.get("record") or {}
        if module not in SHEET_HEADERS:
            return {"ok": False, "message": f"Modul '{module}' tidak valid."}

        rows, headers, ws = read_sheet_cached(ss, module)
        rec_id = str(record.get("id") or "").strip()

        if allowed_subjs is not None and module in ("Materials", "Assignments", "Quizzes", "Grades", "Erapor", "TeacherMappings", "QuizQuestions", "BankSoal"):
            if module in ("QuizQuestions", "BankSoal"):
                target_sid = resolve_quiz_subject_id(record.get("quizId"))
            else:
                target_sid = str(record.get("subjectId") or "").strip()
                if not target_sid and rec_id:
                    ex_row = next((r for r in rows if str(r.get("id")) == rec_id), None)
                    if ex_row:
                        target_sid = str(ex_row.get("subjectId") or "").strip()

            if target_sid not in allowed_subjs:
                return {
                    "ok": False,
                    "message": "Akses ditolak: Anda hanya dapat mengelola data sesuai mata pelajaran yang Anda ampu."
                }

        now_str = now_wib_iso()

        for key in record.keys():
            if not key.startswith("_"):
                safe_update_header(ws, headers, key)

        if rec_id:
            target = next((r for r in rows if str(r.get("id")) == rec_id), None)
            if not target:
                return {"ok": False, "message": "Data yang akan diubah tidak ditemukan."}

            merged = dict(target)
            pw_col = "passwordHash" if "passwordHash" in headers else "password"
            for k, v in record.items():
                if module == "Users" and k in ("password", "passwordHash"):
                    if str(v).strip():
                        merged[pw_col] = hash_password(v)
                else:
                    merged[k] = v

            if "updatedAt" in headers:
                merged["updatedAt"] = now_str

            row_values = [merged.get(h, "") for h in headers]
            ws.update(f"A{target['_row']}", [row_values])
            invalidate_sheet_cache(module)
            return {"ok": True, "data": {"id": rec_id}}
        else:
            new_id = f"{module[:3].lower()}_{uuid.uuid4().hex[:8]}"
            new_row = dict(record)
            new_row["id"] = new_id

            if module == "Users":
                pw_col = "passwordHash" if "passwordHash" in headers else "password"
                if new_row.get("role") == "student":
                    new_row[pw_col] = hash_password(DEFAULT_STUDENT_PASSWORD)
                else:
                    raw_pw = str(new_row.get("password") or new_row.get("passwordHash") or "").strip()
                    if len(raw_pw) < 6:
                        return {"ok": False, "message": "Kata sandi minimal 6 karakter."}
                    new_row[pw_col] = hash_password(raw_pw)

            if "createdBy" in headers and not new_row.get("createdBy"):
                new_row["createdBy"] = user.get("id", "")
            if "createdByName" in headers and not new_row.get("createdByName"):
                new_row["createdByName"] = user.get("fullName", "")
            if "createdAt" in headers:
                new_row["createdAt"] = now_str
            if "updatedAt" in headers:
                new_row["updatedAt"] = now_str

            ws.append_row([new_row.get(h, "") for h in headers])
            invalidate_sheet_cache(module)
            return {"ok": True, "data": {"id": new_id}}

    if action == "archive":
        module = payload.get("module")
        rec_id = str(payload.get("id") or "").strip()
        if module not in SHEET_HEADERS or not rec_id:
            return {"ok": False, "message": "Parameter arsip tidak lengkap."}

        rows, headers, ws = read_sheet_cached(ss, module)
        target = next((r for r in rows if str(r.get("id")) == rec_id), None)
        if not target:
            return {"ok": False, "message": "Data tidak ditemukan."}

        if allowed_subjs is not None and module in ("Materials", "Assignments", "Quizzes", "Grades", "Erapor", "TeacherMappings", "QuizQuestions", "BankSoal"):
            if module in ("QuizQuestions", "BankSoal"):
                target_sid = resolve_quiz_subject_id(target.get("quizId"))
            else:
                target_sid = str(target.get("subjectId") or "").strip()
            if target_sid not in allowed_subjs:
                return {
                    "ok": False,
                    "message": "Akses ditolak: Anda tidak dapat menghapus/mengarsipkan data mapel lain."
                }

        if module in ("Attendance", "QuizQuestions", "BankSoal"):
            ws.delete_rows(target["_row"])
        elif "status" in headers:
            col_idx = headers.index("status") + 1
            ws.update_cell(target["_row"], col_idx, "inactive")
        else:
            ws.delete_rows(target["_row"])

        invalidate_sheet_cache(module)
        return {"ok": True, "data": {"id": rec_id}}

    if action == "getAttendanceSheet":
        class_id = str(payload.get("classId") or "").strip()
        subject_id = str(payload.get("subjectId") or "").strip()
        date_str = str(payload.get("date") or "").strip()

        if allowed_subjs is not None and subject_id and subject_id not in allowed_subjs:
            return {"ok": False, "message": "Mata pelajaran ini tidak termasuk dalam mapel yang Anda ampu."}

        users, _, _ = read_sheet_cached(ss, "Users")
        classes, _, _ = read_sheet_cached(ss, "Classes")
        subjects, _, _ = read_sheet_cached(ss, "Subjects")
        att_rows, _, _ = read_sheet_cached(ss, "Attendance")

        class_obj = next((c for c in classes if str(c.get("id")) == class_id), {})
        subj_obj = next((s for s in subjects if str(s.get("id")) == subject_id), {})

        existing_map = {}
        for a in att_rows:
            if (str(a.get("classId")) == class_id and
                str(a.get("subjectId", "")).strip() == subject_id and
                str(a.get("date", "")).startswith(date_str)):
                existing_map[str(a.get("studentId"))] = a

        students = [
            u for u in users
            if u.get("role") == "student" and u.get("status") != "inactive" and str(u.get("classId")) == class_id
        ]
        students.sort(key=lambda x: str(x.get("fullName", "")).lower())

        sheet_students = []
        for s in students:
            ex = existing_map.get(str(s["id"]))
            sheet_students.append({
                "studentId": s["id"],
                "username": s.get("username", ""),
                "fullName": s.get("fullName", ""),
                "status": ex.get("status", "Hadir") if ex else "Hadir",
                "note": ex.get("note", "") if ex else "",
                "createdByName": ex.get("createdByName", "") if ex else ""
            })

        return {
            "ok": True,
            "data": {
                "classId": class_id,
                "className": class_obj.get("name", "Kelas"),
                "subjectId": subject_id,
                "subjectName": subj_obj.get("name", "Umum / Absensi Harian") if subject_id else "Umum / Absensi Harian",
                "date": date_str,
                "hasExisting": len(existing_map) > 0,
                "students": sheet_students
            }
        }

    if action == "saveAttendanceBatch":
        class_id = str(payload.get("classId") or "").strip()
        subject_id = str(payload.get("subjectId") or "").strip()
        date_str = str(payload.get("date") or "").strip()
        entries = payload.get("entries") or []

        if allowed_subjs is not None and subject_id and subject_id not in allowed_subjs:
            return {"ok": False, "message": "Anda tidak berhak menyimpan absensi untuk mapel di luar yang Anda ampu."}

        att_rows, headers, ws = read_sheet_cached(ss, "Attendance")
        existing_map = {}
        for a in att_rows:
            if (str(a.get("classId")) == class_id and
                str(a.get("subjectId", "")).strip() == subject_id and
                str(a.get("date", "")).startswith(date_str)):
                existing_map[str(a.get("studentId"))] = a

        inserted = 0
        updated = 0
        new_rows_batch = []
        now_str = now_wib_iso()

        for ent in entries:
            sid = str(ent.get("studentId") or "").strip()
            status_val = str(ent.get("status") or "Hadir").strip()
            note_val = str(ent.get("note") or "").strip()

            if sid in existing_map:
                ex = existing_map[sid]
                ex["status"] = status_val
                ex["note"] = note_val
                ex["createdBy"] = user.get("id", "")
                ex["createdByName"] = user.get("fullName", "")
                ex["updatedAt"] = now_str
                ws.update(f"A{ex['_row']}", [[ex.get(h, "") for h in headers]])
                updated += 1
            else:
                new_rec = {
                    "id": f"att_{uuid.uuid4().hex[:8]}",
                    "date": date_str,
                    "classId": class_id,
                    "subjectId": subject_id,
                    "studentId": sid,
                    "status": status_val,
                    "note": note_val,
                    "createdBy": user.get("id", ""),
                    "createdByName": user.get("fullName", ""),
                    "updatedAt": now_str
                }
                new_rows_batch.append([new_rec.get(h, "") for h in headers])
                inserted += 1

        if new_rows_batch:
            ws.append_rows(new_rows_batch)

        invalidate_sheet_cache("Attendance")
        return {"ok": True, "data": {"inserted": inserted, "updated": updated}}

    if action == "getAttendanceRecap":
        month = str(payload.get("month") or "").strip()
        class_id = str(payload.get("classId") or "").strip()
        subject_id = str(payload.get("subjectId") or "").strip()

        if allowed_subjs is not None and subject_id and subject_id != "__none__" and subject_id not in allowed_subjs:
            return {"ok": False, "message": "Rekap absensi mapel ini tidak termasuk dalam mapel yang Anda ampu."}

        users, _, _ = read_sheet_cached(ss, "Users")
        classes, _, _ = read_sheet_cached(ss, "Classes")
        subjects, _, _ = read_sheet_cached(ss, "Subjects")
        att_rows, _, _ = read_sheet_cached(ss, "Attendance")

        classes_map = {c["id"]: c.get("name", "") for c in classes}
        subjects_map = {s["id"]: s.get("name", "") for s in subjects}
        students_map = {u["id"]: u for u in users if u.get("role") == "student"}

        filtered_records = []
        summary = {"total": 0, "Hadir": 0, "Sakit": 0, "Izin": 0, "Alpa": 0, "hadirPct": 0}
        per_student = {}

        for u in users:
            if u.get("role") == "student" and u.get("status") != "inactive":
                if class_id and str(u.get("classId")) != class_id:
                    continue
                per_student[u["id"]] = {
                    "studentId": u["id"],
                    "username": u.get("username", ""),
                    "fullName": u.get("fullName", ""),
                    "className": classes_map.get(u.get("classId"), "-"),
                    "Hadir": 0, "Sakit": 0, "Izin": 0, "Alpa": 0, "total": 0, "hadirPct": 0
                }

        for a in att_rows:
            d_str = str(a.get("date", ""))
            if month and not d_str.startswith(month):
                continue
            if class_id and str(a.get("classId")) != class_id:
                continue
            a_sid = str(a.get("subjectId", "")).strip()
            if subject_id == "__none__" and a_sid != "":
                continue
            if subject_id and subject_id != "__none__" and a_sid != subject_id:
                continue
            if not subject_id and allowed_subjs is not None and a_sid and a_sid not in allowed_subjs:
                continue

            st_val = a.get("status", "Hadir")
            sid = str(a.get("studentId"))
            stu_obj = students_map.get(sid, {})

            summary["total"] += 1
            if st_val in summary:
                summary[st_val] += 1

            if sid in per_student:
                per_student[sid]["total"] += 1
                if st_val in per_student[sid]:
                    per_student[sid][st_val] += 1

            filtered_records.append({
                "id": a.get("id", ""),
                "date": d_str,
                "classId": a.get("classId", ""),
                "className": classes_map.get(a.get("classId"), "-"),
                "subjectId": a.get("subjectId", ""),
                "subjectName": subjects_map.get(a.get("subjectId"), "Umum") if a.get("subjectId") else "Umum",
                "studentId": sid,
                "studentName": stu_obj.get("fullName", "-"),
                "status": st_val,
                "note": a.get("note", ""),
                "createdByName": a.get("createdByName", "-")
            })

        if summary["total"] > 0:
            summary["hadirPct"] = round((summary["Hadir"] / summary["total"]) * 100)

        student_recap_list = list(per_student.values())
        for item in student_recap_list:
            if item["total"] > 0:
                item["hadirPct"] = round((item["Hadir"] / item["total"]) * 100)
        student_recap_list.sort(key=lambda x: (x["className"], x["fullName"].lower()))

        return {
            "ok": True,
            "data": {
                "month": month,
                "className": classes_map.get(class_id, "Semua Kelas") if class_id else "Semua Kelas",
                "subjectName": "Umum / Tanpa Mapel" if subject_id == "__none__" else (subjects_map.get(subject_id, "Semua Mata Pelajaran") if subject_id else "Semua Mata Pelajaran"),
                "summary": summary,
                "studentRecap": student_recap_list,
                "records": filtered_records
            }
        }

    # ================= MODUL NILAI & E-RAPOR LENGKAP (PORTAL GURU & ERAPOR.HTML) =================
    if action_lower in (
        "geteraporsheet", "geteraporgradesheet", "geteraporvalues",
        "getgradesheet", "loaderaporsheet", "getteachereraporsheet", "geterapordata"
    ):
        class_id = str(payload.get("classId") or "").strip()
        subject_id = str(payload.get("subjectId") or "").strip()
        academic_year = str(payload.get("academicYear") or "").strip()
        semester = str(payload.get("semester") or "").strip()
        religion_filter = str(payload.get("religion") or payload.get("filterAgama") or "").strip()

        if allowed_subjs is not None and subject_id and subject_id not in allowed_subjs:
            return {"ok": False, "message": "Anda tidak berhak mengakses nilai e-Rapor untuk mata pelajaran di luar ampuan Anda."}

        users, _, _ = read_sheet_cached(ss, "Users")
        classes, _, _ = read_sheet_cached(ss, "Classes")
        subjects, _, _ = read_sheet_cached(ss, "Subjects")
        erapor_rows, _, _ = read_sheet_cached(ss, "Erapor")
        notes_rows, _, _ = read_sheet_cached(ss, "EraporNotes")

        active_subjs = [
            {"id": s.get("id", ""), "name": s.get("name", ""), "code": s.get("code", "")}
            for s in subjects
            if s.get("status") != "inactive"
            and (allowed_subjs is None or str(s.get("id") or "").strip() in allowed_subjs)
        ]

        if not class_id:
            return {"ok": True, "data": {"subjects": active_subjs, "students": [], "records": []}}

        class_obj = next((c for c in classes if str(c.get("id")) == class_id), {})
        subj_obj = next((s for s in subjects if str(s.get("id")) == subject_id), {})

        existing_map = {}
        for er in erapor_rows:
            if (
                str(er.get("classId", "")).strip() == class_id
                and (not subject_id or str(er.get("subjectId", "")).strip() == subject_id)
                and (allowed_subjs is None or str(er.get("subjectId", "")).strip() in allowed_subjs)
                and (not academic_year or str(er.get("academicYear", "")).strip() == academic_year)
                and (not semester or str(er.get("semester", "")).strip() == semester)
            ):
                existing_map[str(er.get("studentId", "")).strip()] = er

        notes_map = {}
        for nt in notes_rows:
            if (
                str(nt.get("classId", "")).strip() == class_id
                and (not academic_year or str(nt.get("academicYear", "")).strip() == academic_year)
                and (not semester or str(nt.get("semester", "")).strip() == semester)
            ):
                notes_map[str(nt.get("studentId", "")).strip()] = nt

        students = [
            u for u in users
            if u.get("role") == "student"
            and u.get("status") != "inactive"
            and str(u.get("classId", "")).strip() == class_id
        ]
        if religion_filter and religion_filter.lower() not in ("all", "semua", "semua agama"):
            students = [
                u for u in students
                if str(u.get("religion", "")).strip().lower() == religion_filter.lower()
            ]
        students.sort(key=lambda x: str(x.get("fullName", "")).lower())

        sheet_rows = []
        for s in students:
            sid = str(s.get("id", "")).strip()
            ex = existing_map.get(sid, {})
            nt = notes_map.get(sid, {})
            score_val = ex.get("finalScore", "")
            pred_val = ex.get("predicate", "") or compute_predicate_from_score(score_val)
            sheet_rows.append({
                "id": ex.get("id", ""),
                "studentId": sid,
                "nisn": s.get("username", ""),
                "username": s.get("username", ""),
                "fullName": s.get("fullName", ""),
                "gender": s.get("gender", ""),
                "religion": s.get("religion", ""),
                "classId": class_id,
                "className": class_obj.get("name", ""),
                "subjectId": subject_id,
                "subjectName": subj_obj.get("name", ""),
                "academicYear": academic_year,
                "semester": semester,
                "finalScore": score_val,
                "score": score_val,
                "predicate": pred_val,
                "description": ex.get("description", ""),
                "updatedAt": ex.get("updatedAt", ""),
                "noteId": nt.get("id", ""),
                "pramukaPredikat": nt.get("pramukaPredikat", ""),
                "pramukaDesc": nt.get("pramukaDesc", ""),
                "volyPredikat": nt.get("volyPredikat", ""),
                "volyDesc": nt.get("volyDesc", ""),
                "homeroomNote": nt.get("homeroomNote", "")
            })

        return {
            "ok": True,
            "data": {
                "classId": class_id,
                "className": class_obj.get("name", ""),
                "subjectId": subject_id,
                "subjectName": subj_obj.get("name", ""),
                "academicYear": academic_year,
                "semester": semester,
                "subjects": active_subjs,
                "students": sheet_rows,
                "records": sheet_rows,
                "rows": sheet_rows
            }
        }

    if action_lower in (
        "saveeraporbatch", "saveeraporgradesbatch", "savegradebatch",
        "saveeraporvalues", "saveteachereraporbatch"
    ):
        entries = payload.get("entries") or payload.get("records") or payload.get("rows") or []
        class_id = str(payload.get("classId") or "").strip()
        subject_id = str(payload.get("subjectId") or "").strip()
        academic_year = str(payload.get("academicYear") or "").strip()
        semester = str(payload.get("semester") or "").strip()

        if allowed_subjs is not None and subject_id and subject_id not in allowed_subjs:
            return {"ok": False, "message": "Anda tidak berhak menyimpan nilai e-Rapor untuk mapel di luar ampuan Anda."}

        rows, headers, ws = read_sheet_cached(ss, "Erapor")
        by_id = {str(r.get("id")): r for r in rows if r.get("id")}
        by_composite = {}
        for r in rows:
            key = (
                str(r.get("studentId", "")).strip(),
                str(r.get("classId", "")).strip(),
                str(r.get("subjectId", "")).strip(),
                str(r.get("academicYear", "")).strip(),
                str(r.get("semester", "")).strip()
            )
            by_composite[key] = r

        new_batch = []
        now_str = now_wib_iso()
        saved_count = 0

        for ent in entries:
            sid = str(ent.get("studentId") or "").strip()
            if not sid:
                continue

            cid = str(ent.get("classId") or class_id).strip()
            subid = str(ent.get("subjectId") or subject_id).strip()
            if allowed_subjs is not None and subid not in allowed_subjs:
                continue

            ay = str(ent.get("academicYear") or academic_year).strip()
            sem = str(ent.get("semester") or semester).strip()
            raw_score = ent.get("finalScore") if ent.get("finalScore") is not None else ent.get("score", "")
            final_score = str(raw_score).strip() if raw_score is not None else ""
            predicate = str(ent.get("predicate") or "").strip() or compute_predicate_from_score(final_score)
            description = str(ent.get("description") or "").strip()

            rec_id = str(ent.get("id") or "").strip()
            target = by_id.get(rec_id) if (rec_id and rec_id in by_id) else by_composite.get((sid, cid, subid, ay, sem))

            if target:
                target["finalScore"] = final_score
                target["predicate"] = predicate
                target["description"] = description
                target["updatedAt"] = now_str
                ws.update(f"A{target['_row']}", [[target.get(h, "") for h in headers]])
                saved_count += 1
            else:
                if final_score == "" and not predicate and not description:
                    continue
                new_rec = {
                    "id": f"erp_{uuid.uuid4().hex[:8]}",
                    "studentId": sid,
                    "classId": cid,
                    "subjectId": subid,
                    "academicYear": ay,
                    "semester": sem,
                    "finalScore": final_score,
                    "predicate": predicate,
                    "description": description,
                    "updatedAt": now_str
                }
                new_batch.append([new_rec.get(h, "") for h in headers])
                saved_count += 1

        if new_batch:
            ws.append_rows(new_batch)

        invalidate_sheet_cache("Erapor")
        return {"ok": True, "data": {"saved": saved_count, "updated": saved_count}}

    if action == "saveEraporNotesBatch":
        entries = payload.get("entries") or []
        rows, headers, ws = read_sheet_cached(ss, "EraporNotes")
        by_id = {str(r.get("id")): r for r in rows if r.get("id")}
        new_batch = []
        now_str = now_wib_iso()

        for ent in entries:
            rec_id = str(ent.get("id") or "").strip()
            has_content = any([
                rec_id,
                ent.get("pramukaPredikat"),
                ent.get("pramukaDesc"),
                ent.get("volyPredikat"),
                ent.get("volyDesc"),
                ent.get("homeroomNote")
            ])
            if not has_content:
                continue

            if rec_id and rec_id in by_id:
                target = by_id[rec_id]
                for k in ("pramukaPredikat", "pramukaDesc", "volyPredikat", "volyDesc", "homeroomNote"):
                    target[k] = ent.get(k, "")
                target["updatedAt"] = now_str
                ws.update(f"A{target['_row']}", [[target.get(h, "") for h in headers]])
            else:
                new_rec = {
                    "id": f"ern_{uuid.uuid4().hex[:8]}",
                    "studentId": ent.get("studentId", ""),
                    "classId": ent.get("classId", ""),
                    "academicYear": ent.get("academicYear", ""),
                    "semester": ent.get("semester", ""),
                    "pramukaPredikat": ent.get("pramukaPredikat", ""),
                    "pramukaDesc": ent.get("pramukaDesc", ""),
                    "volyPredikat": ent.get("volyPredikat", ""),
                    "volyDesc": ent.get("volyDesc", ""),
                    "homeroomNote": ent.get("homeroomNote", ""),
                    "updatedAt": now_str
                }
                new_batch.append([new_rec.get(h, "") for h in headers])

        if new_batch:
            ws.append_rows(new_batch)

        invalidate_sheet_cache("EraporNotes")
        return {"ok": True, "data": {"saved": len(entries)}}

    if action == "settings":
        rows, _, _ = read_sheet_cached(ss, "Settings")
        return {"ok": True, "data": [{"key": r.get("key", ""), "value": r.get("value", "")} for r in rows]}

    if action == "saveSettings":
        values = payload.get("values") or {}
        rows, headers, ws = read_sheet_cached(ss, "Settings")
        by_key = {str(r.get("key")): r for r in rows if r.get("key")}
        now_str = now_wib_iso()

        for k, v in values.items():
            if k in by_key:
                target = by_key[k]
                target["value"] = str(v)
                target["updatedAt"] = now_str
                ws.update(f"A{target['_row']}", [[target.get(h, "") for h in headers]])
            else:
                ws.append_row([k, str(v), now_str])

        invalidate_sheet_cache("Settings")
        return {"ok": True, "data": {"updated": len(values)}}

    if action == "changePassword":
        curr_pass = str(payload.get("currentPassword") or "")
        new_pass = str(payload.get("newPassword") or "")
        if len(new_pass) < 6:
            return {"ok": False, "message": "Kata sandi baru minimal 6 karakter."}

        rows, headers, ws = read_sheet_cached(ss, "Users")
        target = next((r for r in rows if str(r.get("id")) == str(user.get("id"))), None)
        if not target:
            return {"ok": False, "message": "Data pengguna tidak ditemukan."}

        stored_pw = target.get("password") or target.get("passwordHash") or ""
        if not verify_password(curr_pass, stored_pw):
            return {"ok": False, "message": "Kata sandi saat ini tidak sesuai."}

        now_str = now_wib_iso()
        pw_col = "passwordHash" if "passwordHash" in headers else "password"
        target[pw_col] = hash_password(new_pass)
        if "updatedAt" in headers:
            target["updatedAt"] = now_str
        ws.update(f"A{target['_row']}", [[target.get(h, "") for h in headers]])
        invalidate_sheet_cache("Users")
        return {"ok": True, "data": {"message": "Kata sandi berhasil diperbarui."}}

    # ================= MODUL KUIS ONLINE SISWA & GURU =================
    if action_lower in ("getquiz", "getquizdetails", "startquiz", "loadquiz"):
        quiz_id = str(
            payload.get("quizId")
            or payload.get("id")
            or payload.get("quiz_id")
            or ""
        ).strip()

        quizzes, _, _ = read_sheet_cached(ss, "Quizzes")
        subjects, _, _ = read_sheet_cached(ss, "Subjects")
        classes, _, _ = read_sheet_cached(ss, "Classes")
        q_rows, _, _ = read_sheet_cached(ss, "QuizQuestions")
        bank_rows, _, _ = read_sheet_cached(ss, "BankSoal")
        sub_rows, _, _ = read_sheet_cached(ss, "QuizSubmissions")
        att_rows, _, _ = read_sheet_cached(ss, "QuizAttempts")

        subj_map = {s.get("id"): s.get("name", "") for s in subjects}
        cls_map = {c.get("id"): c.get("name", "") for c in classes}

        all_q_sources = []
        for qr in q_rows:
            item = {k: v for k, v in qr.items() if k != "_row"}
            all_q_sources.append(item)
        for br in bank_rows:
            item = {k: v for k, v in br.items() if k != "_row"}
            all_q_sources.append(item)

        actor_id = str(user.get("id") or "").strip()

        if user_role in ("teacher", "principal", "admin", "superadmin"):
            if not quiz_id:
                quiz_list = []
                for qz in quizzes:
                    q_item = {k: v for k, v in qz.items() if k != "_row"}
                    q_sid = str(q_item.get("subjectId") or "").strip()
                    if allowed_subjs is not None and q_sid not in allowed_subjs:
                        continue
                    qid = str(q_item.get("id") or "").strip()
                    q_item["subjectName"] = subj_map.get(q_sid, "-")
                    q_item["className"] = cls_map.get(q_item.get("classId"), "-")
                    q_item["questionCount"] = sum(1 for x in all_q_sources if str(x.get("quizId") or "").strip() == qid)
                    quiz_list.append(q_item)
                return {"ok": True, "data": quiz_list, "quizzes": quiz_list}

            quiz_obj = next((q for q in quizzes if str(q.get("id") or "").strip() == quiz_id), None)
            if not quiz_obj:
                return {"ok": False, "message": "Data kuis tidak ditemukan."}
            quiz_clean = {k: v for k, v in quiz_obj.items() if k != "_row"}
            q_sid = str(quiz_clean.get("subjectId") or "").strip()
            if allowed_subjs is not None and q_sid not in allowed_subjs:
                return {"ok": False, "message": "Kuis ini berada di luar mata pelajaran yang Anda ampu."}

            quiz_clean["subjectName"] = subj_map.get(q_sid, "-")
            quiz_clean["className"] = cls_map.get(quiz_clean.get("classId"), "-")
            matched_questions = [q for q in all_q_sources if str(q.get("quizId") or "").strip() == quiz_id]
            matched_questions.sort(key=lambda x: int(x.get("order") or 0) if str(x.get("order") or "").isdigit() else 999)
            for idx, mq in enumerate(matched_questions, start=1):
                mq["number"] = idx

            return {
                "ok": True,
                "data": {
                    "quiz": quiz_clean,
                    "questions": matched_questions
                }
            }

        student_class_id = str(user.get("classId") or "").strip()
        student_class_name = str(cls_map.get(student_class_id) or user.get("className") or "").strip().lower()

        def normalize_grade_token(raw_text):
            txt = str(raw_text or "").strip().lower()
            if not txt:
                return ""
            for rom, ang in [("ix", "9"), ("viii", "8"), ("vii", "7")]:
                if f"kelas {rom}" in txt or txt == rom or txt.startswith(rom + " "):
                    return ang
            for dig in ("9", "8", "7"):
                if f"kelas {dig}" in txt or txt == dig or txt.startswith(dig + " "):
                    return dig
            return txt

        student_grade = normalize_grade_token(student_class_name)

        def is_quiz_allowed_for_student(q_item):
            q_cls = str(q_item.get("classId") or "").strip()
            q_cls_name = str(cls_map.get(q_cls) or q_item.get("className") or "").strip().lower()
            q_grade = normalize_grade_token(q_cls_name or q_cls)

            if student_class_id:
                if not q_cls:
                    return False
                if q_cls == student_class_id:
                    return True
                if q_cls_name and student_class_name and q_cls_name == student_class_name:
                    return True
                if q_grade and student_grade and q_grade == student_grade and len(q_cls_name) <= 8:
                    return True
                return False

            return not q_cls

        if not quiz_id:
            quiz_list = []
            for qz in quizzes:
                q_item = {k: v for k, v in qz.items() if k != "_row"}
                if str(q_item.get("published", "")).lower() != "true" and str(q_item.get("status", "")).lower() != "published":
                    continue
                if not is_quiz_allowed_for_student(q_item):
                    continue

                q_cls = str(q_item.get("classId") or "").strip()
                qid = str(q_item.get("id") or "").strip()
                q_item["subjectName"] = subj_map.get(q_item.get("subjectId"), "-")
                q_item["className"] = cls_map.get(q_cls, "-")
                q_item["questionCount"] = sum(1 for x in all_q_sources if str(x.get("quizId") or "").strip() == qid)

                done_sub = next(
                    (s for s in sub_rows
                     if str(s.get("quizId") or "").strip() == qid
                     and str(s.get("studentId") or "").strip() == actor_id),
                    None
                )
                done_att = next(
                    (a for a in att_rows
                     if str(a.get("quizId") or "").strip() == qid
                     and str(a.get("studentId") or "").strip() == actor_id
                     and str(a.get("status") or "").lower() in ("submitted", "completed", "done")),
                    None
                )
                done_rec = done_sub or done_att
                q_item["submitted"] = bool(done_rec)
                q_item["score"] = done_rec.get("score", "") if done_rec else ""
                q_item["maxScore"] = done_rec.get("maxScore", "") if done_rec else ""
                quiz_list.append(q_item)

            return {"ok": True, "data": quiz_list, "quizzes": quiz_list}

        quiz_obj = next((q for q in quizzes if str(q.get("id") or "").strip() == quiz_id), None)
        if not quiz_obj:
            return {"ok": False, "message": "Data kuis tidak ditemukan."}

        quiz_clean = {k: v for k, v in quiz_obj.items() if k != "_row"}
        if not is_quiz_allowed_for_student(quiz_clean):
            return {"ok": False, "message": "Kuis ini bukan untuk kelas/jenjang Anda."}

        quiz_clean["subjectName"] = subj_map.get(quiz_clean.get("subjectId"), "-")
        quiz_clean["className"] = cls_map.get(quiz_clean.get("classId"), "-")

        matched_questions = [
            q for q in all_q_sources
            if str(q.get("quizId") or "").strip() == quiz_id
        ]
        matched_questions.sort(key=lambda x: int(x.get("order") or 0) if str(x.get("order") or "").isdigit() else 999)

        safe_questions = []
        for idx, mq in enumerate(matched_questions, start=1):
            q_copy = dict(mq)
            q_copy.pop("answer", None)
            q_copy["number"] = idx
            safe_questions.append(q_copy)

        existing_sub = next(
            ({k: v for k, v in s.items() if k != "_row"} for s in sub_rows
             if str(s.get("quizId") or "").strip() == quiz_id
             and str(s.get("studentId") or "").strip() == actor_id),
            None
        )

        return {
            "ok": True,
            "data": {
                "quiz": quiz_clean,
                "questions": safe_questions,
                "submission": existing_sub
            }
        }

    if action_lower in ("submitquiz", "savequizsubmission", "finishquiz"):
        quiz_id = str(
            payload.get("quizId")
            or payload.get("id")
            or payload.get("quiz_id")
            or ""
        ).strip()
        answers = payload.get("answers") or {}
        if not quiz_id:
            return {"ok": False, "message": "ID kuis tidak ditemukan."}

        quizzes, _, _ = read_sheet_cached(ss, "Quizzes")
        classes, _, _ = read_sheet_cached(ss, "Classes")
        cls_map = {c.get("id"): c.get("name", "") for c in classes}
        student_class_id = str(user.get("classId") or "").strip()
        quiz_obj = next((q for q in quizzes if str(q.get("id") or "").strip() == quiz_id), None)
        if quiz_obj and student_class_id:
            q_cls = str(quiz_obj.get("classId") or "").strip()
            if q_cls and q_cls != student_class_id:
                q_cls_name = str(cls_map.get(q_cls) or "").strip().lower()
                s_cls_name = str(cls_map.get(student_class_id) or user.get("className") or "").strip().lower()
                if q_cls_name != s_cls_name:
                    return {"ok": False, "message": "Anda tidak berhak mengerjakan kuis untuk kelas lain."}

        q_rows, _, _ = read_sheet_cached(ss, "QuizQuestions")
        bank_rows, _, _ = read_sheet_cached(ss, "BankSoal")
        questions = [
            q for q in (q_rows + bank_rows)
            if str(q.get("quizId") or "").strip() == quiz_id
        ]

        total_score = 0.0
        max_score = 0.0

        for q in questions:
            qid = str(q.get("id") or "").strip()
            qtype = str(q.get("type") or "multiple_choice").strip().lower()
            pts = float(str(q.get("points") or 10).replace(",", ".") or 10)
            max_score += pts

            user_ans = answers.get(qid) if isinstance(answers, dict) else None
            correct_ans = str(q.get("answer") or "").strip()

            if qtype in ("matching", "jodohkan", "menjodohkan"):
                pairs = [p.strip() for p in correct_ans.split(";") if p.strip()]
                if pairs and isinstance(user_ans, dict):
                    matched_cnt = 0
                    for pair in pairs:
                        if "=" in pair:
                            left, right = [x.strip() for x in pair.split("=", 1)]
                            if str(user_ans.get(left) or "").strip().lower() == right.lower():
                                matched_cnt += 1
                    total_score += (matched_cnt / len(pairs)) * pts
            else:
                if user_ans is not None and str(user_ans).strip().lower() == correct_ans.lower() and correct_ans != "":
                    total_score += pts

        final_score = round(total_score, 2)
        final_max = round(max_score, 2)
        now_str = now_wib_iso()
        student_id = str(user.get("id") or "").strip()

        sub_rows, sub_headers, sub_ws = read_sheet_cached(ss, "QuizSubmissions")
        existing = next(
            (s for s in sub_rows
             if str(s.get("quizId") or "").strip() == quiz_id
             and str(s.get("studentId") or "").strip() == student_id),
            None
        )

        ans_str = json.dumps(answers, ensure_ascii=False) if not isinstance(answers, str) else answers
        if existing:
            existing["answers"] = ans_str
            existing["score"] = final_score
            existing["maxScore"] = final_max
            existing["submittedAt"] = now_str
            sub_ws.update(f"A{existing['_row']}", [[existing.get(h, "") for h in sub_headers]])
            sub_id = existing.get("id", "")
        else:
            sub_id = f"qsb_{uuid.uuid4().hex[:8]}"
            new_sub = {
                "id": sub_id,
                "quizId": quiz_id,
                "studentId": student_id,
                "answers": ans_str,
                "score": final_score,
                "maxScore": final_max,
                "submittedAt": now_str
            }
            sub_ws.append_row([new_sub.get(h, "") for h in sub_headers])

        invalidate_sheet_cache("QuizSubmissions")
        return {
            "ok": True,
            "data": {
                "id": sub_id,
                "score": final_score,
                "maxScore": final_max,
                "submittedAt": now_str
            }
        }

    return {"ok": False, "message": f"Aksi '{action}' belum didukung oleh server."}


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)