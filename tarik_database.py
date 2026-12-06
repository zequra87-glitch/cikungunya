import csv
from datetime import datetime
import json
import os
import re
import gspread

NAMA_FILE_KREDENSIAL = 'credentials.json'
SPREADSHEET_ID = '1PhYGnu5iKlaN3PZERBx_mLRyDYKqTeSCuf_qmB7jocg'
FOLDER_OUTPUT = 'database_lokal'


def bersihkan_nama_file(nama_tab):
    bersih = re.sub(r'[\\/*?:"<>|]', '_', str(nama_tab).strip())
    return bersih or 'tanpa_nama'


def ambil_email_service_account(path_json):
    try:
        with open(path_json, 'r', encoding='utf-8') as f:
            data = json.load(f)
            return data.get('client_email', '(tidak ditemukan di credentials.json)')
    except Exception:
        return '(file credentials.json tidak terbaca)'


def tarik_semua_database():
    if not os.path.exists(NAMA_FILE_KREDENSIAL):
        print(f'[GAGAL] File "{NAMA_FILE_KREDENSIAL}" tidak ditemukan di folder proyek.')
        return

    os.makedirs(FOLDER_OUTPUT, exist_ok=True)
    sa_email = ambil_email_service_account(NAMA_FILE_KREDENSIAL)

    try:
        gc = gspread.service_account(filename=NAMA_FILE_KREDENSIAL)
        sh = gc.open_by_key(SPREADSHEET_ID)
    except Exception as e:
        print(f'[GAGAL TERHUBUNG KE SPREADSHEET] {e}')
        print(f'Pastikan Google Spreadsheet sudah di-Share (Editor) ke email: {sa_email}')
        return

    worksheets = sh.worksheets()
    waktu_tarik = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    semua_database = {}
    baris_ringkasan = [
        f'RINGKASAN DATABASE LMS LISABEL',
        f'Waktu Tarik   : {waktu_tarik}',
        f'Spreadsheet   : {sh.title} ({SPREADSHEET_ID})',
        f'Total Tab     : {len(worksheets)}',
        '=' * 72,
    ]

    print(f'\nTerhubung ke: "{sh.title}" ({len(worksheets)} tab ditemukan)\n')

    for ws in worksheets:
        nama_tab = ws.title
        nama_file = bersihkan_nama_file(nama_tab)
        all_values = ws.get_all_values()

        if not all_values:
            headers = []
            records = []
        else:
            raw_headers = [str(h or '').strip() for h in all_values[0]]
            headers = [h if h else f'kolom_{i+1}' for i, h in enumerate(raw_headers)]
            records = []
            for row in all_values[1:]:
                if not any(str(cell or '').strip() for cell in row):
                    continue
                item = {}
                for idx, h in enumerate(headers):
                    val = row[idx] if idx < len(row) else ''
                    if h not in item:
                        item[h] = val
                records.append(item)

        semua_database[nama_tab] = records

        # Simpan per tab dalam format JSON
        path_json = os.path.join(FOLDER_OUTPUT, f'{nama_file}.json')
        with open(path_json, 'w', encoding='utf-8') as fj:
            json.dump(records, fj, ensure_ascii=False, indent=2)

        # Simpan per tab dalam format CSV
        path_csv = os.path.join(FOLDER_OUTPUT, f'{nama_file}.csv')
        with open(path_csv, 'w', encoding='utf-8-sig', newline='') as fc:
            writer = csv.writer(fc)
            if all_values:
                writer.writerows(all_values)

        info_tab = f'- Tab "{nama_tab}": {len(records)} baris data | Kolom: {headers}'
        print(info_tab)
        baris_ringkasan.append(info_tab)

    # Simpan gabungan seluruh database dalam satu file JSON utama
    path_gabungan = os.path.join(FOLDER_OUTPUT, '_semua_database.json')
    with open(path_gabungan, 'w', encoding='utf-8') as fg:
        json.dump(
            {
                'updatedAt': waktu_tarik,
                'spreadsheetTitle': sh.title,
                'spreadsheetId': SPREADSHEET_ID,
                'tables': semua_database,
            },
            fg,
            ensure_ascii=False,
            indent=2,
        )

    # Simpan ringkasan teks agar mudah dibaca di VS Code
    path_txt = os.path.join(FOLDER_OUTPUT, '_ringkasan_database.txt')
    with open(path_txt, 'w', encoding='utf-8') as ft:
        ft.write('\n'.join(baris_ringkasan) + '\n')

    print(f'\n[SELESAI] Seluruh database berhasil masuk ke folder "{FOLDER_OUTPUT}/" di VS Code.')


if __name__ == '__main__':
    tarik_semua_database()