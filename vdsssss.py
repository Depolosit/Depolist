import telebot
import subprocess
import os
import zipfile
import tempfile
import shutil
from telebot import types
import time
from datetime import datetime
import sqlite3
import logging
import threading
import sys
import atexit
import platform

try:
    import psutil
    PSUTIL_AVAILABLE = True
except ImportError:
    PSUTIL_AVAILABLE = False

TOKEN = '8635425259:AAHq8LvIe7o9NwZWsVkIQoxYgRCCPfYyeUA'
OWNER_ID = 8518038738
ADMIN_ID = 8518038738

REQUIRED_CHANNELS = [
    {
        'id': -1002505564024,
        'name': 'Kanal 1',
        'url': 'https://t.me/+37W3OzXJCPY4YmQ0',
        'username': None
    },
    {
        'id': -1003932599462,
        'name': 'Kanal 2',
        'url': 'https://t.me/+4Zqxc67PXJ9lYzI0',
        'username': None
    },
    {
        'id': -1003921524968,
        'name': 'Kanal 3',
        'url': 'https://t.me/+_l46VkKztP1lYjI6',
        'username': None
    },
    {
        'id': -1003995177457,
        'name': 'Kanal 4',
        'url': 'https://t.me/+R-He20G6gw8zZGYx',
        'username': None
    }
]

FILE_LIMIT_PER_USER = 20
MAX_FILE_SIZE_MB = 20
AUTO_RESTART_ON_CRASH = True
BOT_START_TIME = datetime.now()

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
UPLOAD_BOTS_DIR = os.path.join(BASE_DIR, 'upload_bots')
DATA_DIR = os.path.join(BASE_DIR, 'data')
DATABASE_PATH = os.path.join(DATA_DIR, 'bot.db')
LOGS_DIR = os.path.join(BASE_DIR, 'logs')

os.makedirs(UPLOAD_BOTS_DIR, exist_ok=True)
os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(LOGS_DIR, exist_ok=True)

bot = telebot.TeleBot(TOKEN, parse_mode='HTML')

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(os.path.join(LOGS_DIR, 'bot.log'), encoding='utf-8')
    ]
)
logger = logging.getLogger(__name__)

bot_scripts = {}
user_files = {}
active_users = set()
admin_ids = {ADMIN_ID, OWNER_ID}
pending_approvals = {}
verified_users = set()
banned_users = set()
user_states = {}


def db_connect():
    return sqlite3.connect(DATABASE_PATH, check_same_thread=False)


def init_db():
    conn = db_connect()
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS user_files (
        user_id INTEGER,
        file_name TEXT,
        file_type TEXT,
        status TEXT DEFAULT 'pending',
        upload_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (user_id, file_name))''')
    c.execute('''CREATE TABLE IF NOT EXISTS active_users (
        user_id INTEGER PRIMARY KEY,
        first_name TEXT,
        username TEXT,
        join_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        last_active TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')
    c.execute('''CREATE TABLE IF NOT EXISTS admins (
        user_id INTEGER PRIMARY KEY,
        role TEXT DEFAULT 'admin')''')
    c.execute('''CREATE TABLE IF NOT EXISTS verified_users (
        user_id INTEGER PRIMARY KEY,
        verified_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')
    c.execute('''CREATE TABLE IF NOT EXISTS banned_users (
        user_id INTEGER PRIMARY KEY,
        banned_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        reason TEXT)''')
    c.execute('''CREATE TABLE IF NOT EXISTS bot_stats (
        stat_key TEXT PRIMARY KEY,
        stat_value TEXT)''')
    c.execute('INSERT OR IGNORE INTO admins (user_id, role) VALUES (?, ?)', (OWNER_ID, 'owner'))
    if ADMIN_ID != OWNER_ID:
        c.execute('INSERT OR IGNORE INTO admins (user_id) VALUES (?)', (ADMIN_ID,))
    c.execute("INSERT OR IGNORE INTO bot_stats VALUES ('total_starts', '0')")
    c.execute("INSERT OR IGNORE INTO bot_stats VALUES ('total_uploads', '0')")
    conn.commit()
    conn.close()


def load_data():
    conn = db_connect()
    c = conn.cursor()
    c.execute('SELECT user_id, file_name, file_type, status FROM user_files')
    for uid, fn, ft, st in c.fetchall():
        user_files.setdefault(uid, []).append((fn, ft, st))
    c.execute('SELECT user_id FROM active_users')
    active_users.update(r[0] for r in c.fetchall())
    c.execute('SELECT user_id FROM admins')
    admin_ids.update(r[0] for r in c.fetchall())
    c.execute('SELECT user_id FROM verified_users')
    verified_users.update(r[0] for r in c.fetchall())
    c.execute('SELECT user_id FROM banned_users')
    banned_users.update(r[0] for r in c.fetchall())
    conn.close()


init_db()
load_data()


def increment_stat(key):
    try:
        conn = db_connect()
        c = conn.cursor()
        c.execute("UPDATE bot_stats SET stat_value = CAST(stat_value AS INTEGER) + 1 WHERE stat_key = ?", (key,))
        conn.commit()
        conn.close()
    except Exception:
        pass


def get_stat(key):
    try:
        conn = db_connect()
        c = conn.cursor()
        c.execute("SELECT stat_value FROM bot_stats WHERE stat_key = ?", (key,))
        row = c.fetchone()
        conn.close()
        return row[0] if row else '0'
    except Exception:
        return '0'


def get_uptime():
    delta = datetime.now() - BOT_START_TIME
    days = delta.days
    hours, rem = divmod(int(delta.total_seconds()), 3600)
    minutes, seconds = divmod(rem, 60)
    if days > 0:
        return f"{days}g {hours % 24}s {minutes}d"
    return f"{hours}s {minutes}d {seconds}sn"


def get_user_folder(user_id):
    folder = os.path.join(UPLOAD_BOTS_DIR, str(user_id))
    os.makedirs(folder, exist_ok=True)
    return folder


def get_user_file_count(user_id):
    return len(user_files.get(user_id, []))


def is_bot_running(owner_id, file_name):
    key = f"{owner_id}_{file_name}"
    info = bot_scripts.get(key)
    if info and info.get('process'):
        try:
            return info['process'].poll() is None
        except Exception:
            return False
    return False


def get_running_file(user_id):
    for fn, ft, st in user_files.get(user_id, []):
        if st == 'approved' and is_bot_running(user_id, fn):
            return fn, ft, st
    return None, None, None


def get_active_file(user_id):
    fn, ft, st = get_running_file(user_id)
    if fn:
        return fn, ft, st
    for fn, ft, st in user_files.get(user_id, []):
        if st == 'approved':
            return fn, ft, st
    return None, None, None


def check_channel_membership(user_id):
    for ch in REQUIRED_CHANNELS:
        try:
            member = bot.get_chat_member(ch['id'], user_id)
            if member.status in ['left', 'kicked', 'banned']:
                return False, ch['name']
        except Exception as e:
            logger.error(f"Kanal kontrol hatasi {ch['name']}: {e}")
            return False, ch['name']
    return True, None


def save_user_file(user_id, file_name, file_type, status='pending'):
    try:
        conn = db_connect()
        c = conn.cursor()
        c.execute('INSERT OR REPLACE INTO user_files (user_id, file_name, file_type, status) VALUES (?, ?, ?, ?)',
                  (user_id, file_name, file_type, status))
        conn.commit()
        conn.close()
        user_files.setdefault(user_id, [])
        user_files[user_id] = [(fn, ft, st) for fn, ft, st in user_files[user_id] if fn != file_name]
        user_files[user_id].append((file_name, file_type, status))
        return True
    except Exception as e:
        logger.error(f"Dosya kaydetme hatasi: {e}")
        return False


def register_user(user_id, first_name, username):
    try:
        conn = db_connect()
        c = conn.cursor()
        c.execute('INSERT OR IGNORE INTO active_users (user_id, first_name, username) VALUES (?, ?, ?)',
                  (user_id, first_name, username or ''))
        c.execute('UPDATE active_users SET last_active=CURRENT_TIMESTAMP, first_name=?, username=? WHERE user_id=?',
                  (first_name, username or '', user_id))
        conn.commit()
        conn.close()
        active_users.add(user_id)
    except Exception as e:
        logger.error(f"Kullanici kayit hatasi: {e}")


def ban_user(user_id, reason='Belirtilmedi'):
    try:
        conn = db_connect()
        c = conn.cursor()
        c.execute('INSERT OR REPLACE INTO banned_users (user_id, reason) VALUES (?, ?)', (user_id, reason))
        conn.commit()
        conn.close()
        banned_users.add(user_id)
        return True
    except Exception as e:
        logger.error(f"Ban hatasi: {e}")
        return False


def unban_user(user_id):
    try:
        conn = db_connect()
        c = conn.cursor()
        c.execute('DELETE FROM banned_users WHERE user_id=?', (user_id,))
        conn.commit()
        conn.close()
        banned_users.discard(user_id)
        return True
    except Exception as e:
        logger.error(f"Unban hatasi: {e}")
        return False


def install_requirements(user_folder):
    req_path = os.path.join(user_folder, 'requirements.txt')
    if not os.path.exists(req_path):
        return True, None
    try:
        result = subprocess.run(
            [sys.executable, '-m', 'pip', 'install', '-r', req_path, '--quiet'],
            capture_output=True, text=True, timeout=120
        )
        return result.returncode == 0, (result.stdout + result.stderr).strip()
    except Exception as e:
        return False, str(e)


def run_bot(user_id, file_name, file_path, file_type, notify_on_crash=True):
    def target():
        key = f"{user_id}_{file_name}"
        old = bot_scripts.get(key, {}).get('process')
        if old and old.poll() is None:
            old.terminate()
            time.sleep(1)

        cmd = [sys.executable, '-u', file_path] if file_type == 'py' else ['node', file_path]
        cwd = os.path.dirname(file_path)

        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, bufsize=1, universal_newlines=True, cwd=cwd
            )
        except FileNotFoundError as e:
            logger.error(f"Calistirici bulunamadi: {e}")
            try:
                bot.send_message(user_id, f"{file_name} baslatilirken hata: {e}")
            except Exception:
                pass
            return

        prev_crashes = bot_scripts.get(key, {}).get('crash_count', 0)
        bot_scripts[key] = {
            'process': proc,
            'file_name': file_name,
            'user_id': user_id,
            'file_type': file_type,
            'start_time': datetime.now(),
            'crash_count': prev_crashes
        }

        log_path = os.path.join(LOGS_DIR, f"{user_id}_{file_name}.log")

        def stream(s, p):
            with open(p, 'a', encoding='utf-8', errors='replace') as f:
                for line in s:
                    f.write(line)

        threading.Thread(target=stream, args=(proc.stdout, log_path), daemon=True).start()
        threading.Thread(target=stream, args=(proc.stderr, log_path), daemon=True).start()

        proc.wait()
        exit_code = proc.returncode
        logger.info(f"Bot bitti: {key} | Cikis: {exit_code}")

        if key in bot_scripts and bot_scripts[key]['process'] is proc:
            crash_count = bot_scripts[key].get('crash_count', 0) + 1
            bot_scripts[key]['crash_count'] = crash_count
            if AUTO_RESTART_ON_CRASH and exit_code != 0 and notify_on_crash:
                try:
                    bot.send_message(user_id,
                        f"<b>{file_name}</b> beklenmedik sekilde kapandi (kod: {exit_code}).\n"
                        f"Kilitlenme: {crash_count}\n5 saniye sonra yeniden baslatiliyor...")
                except Exception:
                    pass
                time.sleep(5)
                run_bot(user_id, file_name, file_path, file_type, notify_on_crash=True)

    threading.Thread(target=target, daemon=True).start()


def create_main_keyboard(user_id):
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    if user_id in admin_ids:
        kb.row('YUKLE', 'DOSYALARIM')
        kb.row('HIZ', 'ISTATISTIK')
        kb.row('ONAYLAR', 'KULLANICILAR')
        kb.row('YAYINLA', 'YENILE')
    else:
        kb.row('YUKLE', 'DOSYALARIM')
        kb.row('HIZ', 'ISTATISTIK')
        kb.row('YENILE')
    return kb


def create_files_keyboard(user_id):
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    files = user_files.get(user_id, [])
    buttons = []
    for fn, ft, st in files[:10]:
        display = fn[:18] + '...' if len(fn) > 18 else fn
        buttons.append(display)
    for i in range(0, len(buttons), 2):
        if i + 1 < len(buttons):
            kb.row(buttons[i], buttons[i + 1])
        else:
            kb.row(buttons[i])
    kb.row('ANA MENU')
    return kb


def create_file_control_keyboard(status, is_running):
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    if status == 'approved':
        if is_running:
            kb.row('DURDUR', 'YENIDEN BASLAT')
            kb.row('LOGLAR', 'SIL')
        else:
            kb.row('BASLAT', 'SIL')
            kb.row('GERI')
    else:
        kb.row('GERI')
    kb.row('ANA MENU')
    return kb


def create_channel_keyboard():
    kb = types.InlineKeyboardMarkup()
    for ch in REQUIRED_CHANNELS:
        kb.add(types.InlineKeyboardButton(text=ch['name'], url=ch['url']))
    kb.add(types.InlineKeyboardButton(text='Kontrol Et', callback_data='check_channels'))
    return kb


def create_approval_keyboard(file_id):
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton('Onayla', callback_data=f'approve_{file_id}'),
        types.InlineKeyboardButton('Reddet', callback_data=f'reject_{file_id}')
    )
    return kb


def create_admin_user_keyboard(target_uid, is_banned):
    kb = types.InlineKeyboardMarkup(row_width=2)
    if is_banned:
        kb.add(types.InlineKeyboardButton('Bani Kaldir', callback_data=f'unban_{target_uid}'))
    else:
        kb.add(types.InlineKeyboardButton('Banla', callback_data=f'ban_{target_uid}'))
    kb.add(types.InlineKeyboardButton('Dosyalarini Sil', callback_data=f'delfiles_{target_uid}'))
    return kb


@bot.callback_query_handler(func=lambda c: c.data == 'check_channels')
def cb_check_channels(call):
    user_id = call.from_user.id
    user_name = call.from_user.first_name
    bot.answer_callback_query(call.id, "Kontrol ediliyor...")
    if user_id in banned_users:
        bot.answer_callback_query(call.id, "Hesabiniz banlı.", show_alert=True)
        return
    is_member, ch_name = check_channel_membership(user_id)
    if is_member:
        try:
            conn = db_connect()
            c = conn.cursor()
            c.execute('INSERT OR REPLACE INTO verified_users (user_id, verified_at) VALUES (?, ?)',
                      (user_id, datetime.now().isoformat()))
            conn.commit()
            conn.close()
            verified_users.add(user_id)
        except Exception as e:
            logger.error(f"Dogrulama kayit hatasi: {e}")
            bot.answer_callback_query(call.id, "Hata olustu!", show_alert=True)
            return
        register_user(user_id, user_name, call.from_user.username)
        increment_stat('total_starts')
        try:
            bot.edit_message_text(
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                text=f"Hosgeldin <b>{user_name}</b>! Uyeliginiz dogrulandi.",
                reply_markup=None
            )
        except Exception:
            pass
        bot.send_message(user_id,
            f"Merhaba <b>{user_name}</b>!\n\nYapimci: @SessizYaradan\nKanal: https://t.me/+4Zqxc67PXJ9lYzI0",
            reply_markup=create_main_keyboard(user_id))
    else:
        bot.answer_callback_query(call.id, f"{ch_name} kanalina katilmamissiniz!", show_alert=True)


@bot.callback_query_handler(func=lambda c: c.data.startswith('approve_') or c.data.startswith('reject_'))
def cb_approval(call):
    user_id = call.from_user.id
    if user_id not in admin_ids:
        bot.answer_callback_query(call.id, "Yetkiniz yok!", show_alert=True)
        return
    action, file_id = call.data.split('_', 1)
    if file_id not in pending_approvals:
        bot.answer_callback_query(call.id, "Zaten islendi!", show_alert=True)
        return
    info = pending_approvals[file_id]
    t_uid = info['user_id']
    fn = info['file_name']
    ft = info['file_type']
    if action == 'approve':
        if save_user_file(t_uid, fn, ft, 'approved'):
            user_folder = get_user_folder(t_uid)
            ok, pip_out = install_requirements(user_folder)
            pip_msg = f"\nPip: {pip_out[:150]}" if pip_out and not ok else ""
            try:
                bot.send_message(t_uid, f"<b>{fn}</b> onaylandi.{pip_msg}\nArtik baslatabilirsiniz.")
            except Exception:
                pass
            caption = f"ONAYLANDI\n{info['user_name']} ({t_uid})\n{fn} | {ft.upper()}"
            try:
                bot.edit_message_caption(chat_id=call.message.chat.id,
                    message_id=call.message.message_id, caption=caption, reply_markup=None)
            except Exception:
                try:
                    bot.edit_message_text(chat_id=call.message.chat.id,
                        message_id=call.message.message_id, text=caption, reply_markup=None)
                except Exception:
                    pass
            bot.answer_callback_query(call.id, "Onaylandi!")
    elif action == 'reject':
        user_folder = get_user_folder(t_uid)
        fp = os.path.join(user_folder, fn)
        try:
            if os.path.exists(fp):
                os.remove(fp)
        except Exception:
            pass
        try:
            conn = db_connect()
            c = conn.cursor()
            c.execute('DELETE FROM user_files WHERE user_id=? AND file_name=?', (t_uid, fn))
            conn.commit()
            conn.close()
            if t_uid in user_files:
                user_files[t_uid] = [(f, ft2, st) for f, ft2, st in user_files[t_uid] if f != fn]
            try:
                bot.send_message(t_uid, f"<b>{fn}</b> reddedildi.")
            except Exception:
                pass
            caption = f"REDDEDILDI\n{info['user_name']} ({t_uid})\n{fn}"
            try:
                bot.edit_message_caption(chat_id=call.message.chat.id,
                    message_id=call.message.message_id, caption=caption, reply_markup=None)
            except Exception:
                try:
                    bot.edit_message_text(chat_id=call.message.chat.id,
                        message_id=call.message.message_id, text=caption, reply_markup=None)
                except Exception:
                    pass
            bot.answer_callback_query(call.id, "Reddedildi!")
        except Exception as e:
            logger.error(f"Reddetme hatasi: {e}")
            bot.answer_callback_query(call.id, "Hata olustu!", show_alert=True)
    del pending_approvals[file_id]


@bot.callback_query_handler(func=lambda c: any(c.data.startswith(p) for p in ['ban_', 'unban_', 'delfiles_']))
def cb_admin_actions(call):
    user_id = call.from_user.id
    if user_id not in admin_ids:
        bot.answer_callback_query(call.id, "Yetkiniz yok!", show_alert=True)
        return
    action, rest = call.data.split('_', 1)
    target_uid = int(rest)
    if action == 'ban':
        if target_uid in admin_ids:
            bot.answer_callback_query(call.id, "Admin banlanamazsiniz!", show_alert=True)
            return
        if ban_user(target_uid):
            bot.answer_callback_query(call.id, f"{target_uid} banlandi!")
            try:
                bot.send_message(target_uid, "Hesabiniz banlandi.")
            except Exception:
                pass
        else:
            bot.answer_callback_query(call.id, "Ban hatasi!", show_alert=True)
    elif action == 'unban':
        if unban_user(target_uid):
            bot.answer_callback_query(call.id, f"{target_uid} banı kaldirildi!")
        else:
            bot.answer_callback_query(call.id, "Unban hatasi!", show_alert=True)
    elif action == 'delfiles':
        deleted = 0
        for fn, ft, st in list(user_files.get(target_uid, [])):
            key = f"{target_uid}_{fn}"
            if key in bot_scripts:
                try:
                    bot_scripts[key]['process'].terminate()
                    del bot_scripts[key]
                except Exception:
                    pass
            fp = os.path.join(get_user_folder(target_uid), fn)
            try:
                if os.path.exists(fp):
                    os.remove(fp)
            except Exception:
                pass
            deleted += 1
        try:
            conn = db_connect()
            c = conn.cursor()
            c.execute('DELETE FROM user_files WHERE user_id=?', (target_uid,))
            conn.commit()
            conn.close()
        except Exception:
            pass
        user_files[target_uid] = []
        bot.answer_callback_query(call.id, f"{deleted} dosya silindi!")


@bot.message_handler(commands=['start', 'help', 'menu'])
def cmd_start(message):
    user_id = message.from_user.id
    user_name = message.from_user.first_name
    if user_id in banned_users:
        bot.send_message(user_id, "Hesabiniz banlandi. Adminle iletisime gecin.")
        return
    if user_id in admin_ids or user_id in verified_users:
        register_user(user_id, user_name, message.from_user.username)
        show_main_menu(message)
        return
    text = (
        f"Merhaba <b>{user_name}</b>!\n\n"
        f"Botu kullanmak icin asagidaki kanallara katilmalisin.\n\n"
        f"Yapimci: @SessizYaradan"
    )
    bot.send_message(user_id, text, reply_markup=create_channel_keyboard())


@bot.message_handler(commands=['admin'])
def cmd_admin(message):
    user_id = message.from_user.id
    if user_id not in admin_ids:
        return
    running = sum(1 for s in bot_scripts.values() if s['process'].poll() is None)
    text = (
        f"<b>Admin Paneli</b>\n\n"
        f"Uptime: {get_uptime()}\n"
        f"Kullanici: {len(active_users)}\n"
        f"Dogrulanan: {len(verified_users)}\n"
        f"Banlanan: {len(banned_users)}\n"
        f"Calisan Bot: {running}\n"
        f"Bekleyen Onay: {len(pending_approvals)}\n\n"
        f"/ban [id] [sebep]\n"
        f"/unban [id]\n"
        f"/addadmin [id]\n"
        f"/removeadmin [id]\n"
        f"/userinfo [id]\n"
        f"/stopall\n"
        f"/restartall\n"
        f"/broadcast\n"
        f"/sysstats"
    )
    bot.send_message(user_id, text)


@bot.message_handler(commands=['ban'])
def cmd_ban(message):
    user_id = message.from_user.id
    if user_id not in admin_ids:
        return
    parts = message.text.split(maxsplit=2)
    if len(parts) < 2:
        bot.send_message(user_id, "Kullanim: /ban [id] [sebep]")
        return
    try:
        target = int(parts[1])
        reason = parts[2] if len(parts) > 2 else 'Belirtilmedi'
        if target in admin_ids:
            bot.send_message(user_id, "Admin banlanamazsiniz!")
            return
        if ban_user(target, reason):
            bot.send_message(user_id, f"{target} banlandi. Sebep: {reason}")
            try:
                bot.send_message(target, f"Hesabiniz banlandi.\nSebep: {reason}")
            except Exception:
                pass
        else:
            bot.send_message(user_id, "Ban basarisiz.")
    except ValueError:
        bot.send_message(user_id, "Gecersiz ID.")


@bot.message_handler(commands=['unban'])
def cmd_unban(message):
    user_id = message.from_user.id
    if user_id not in admin_ids:
        return
    parts = message.text.split()
    if len(parts) < 2:
        bot.send_message(user_id, "Kullanim: /unban [id]")
        return
    try:
        target = int(parts[1])
        if unban_user(target):
            bot.send_message(user_id, f"{target} banı kaldirildi.")
            try:
                bot.send_message(target, "Hesabinizin bani kaldirildi. /start ile devam edebilirsiniz.")
            except Exception:
                pass
        else:
            bot.send_message(user_id, "Unban basarisiz.")
    except ValueError:
        bot.send_message(user_id, "Gecersiz ID.")


@bot.message_handler(commands=['addadmin'])
def cmd_add_admin(message):
    user_id = message.from_user.id
    if user_id != OWNER_ID:
        bot.send_message(user_id, "Sadece sahip kullanabilir.")
        return
    parts = message.text.split()
    if len(parts) < 2:
        bot.send_message(user_id, "Kullanim: /addadmin [id]")
        return
    try:
        target = int(parts[1])
        conn = db_connect()
        c = conn.cursor()
        c.execute('INSERT OR IGNORE INTO admins (user_id) VALUES (?)', (target,))
        conn.commit()
        conn.close()
        admin_ids.add(target)
        bot.send_message(user_id, f"{target} admin yapildi.")
        try:
            bot.send_message(target, "Admin yetkiniz verildi.")
        except Exception:
            pass
    except ValueError:
        bot.send_message(user_id, "Gecersiz ID.")


@bot.message_handler(commands=['removeadmin'])
def cmd_remove_admin(message):
    user_id = message.from_user.id
    if user_id != OWNER_ID:
        bot.send_message(user_id, "Sadece sahip kullanabilir.")
        return
    parts = message.text.split()
    if len(parts) < 2:
        bot.send_message(user_id, "Kullanim: /removeadmin [id]")
        return
    try:
        target = int(parts[1])
        if target == OWNER_ID:
            bot.send_message(user_id, "Sahip kaldirilmaz.")
            return
        conn = db_connect()
        c = conn.cursor()
        c.execute('DELETE FROM admins WHERE user_id=?', (target,))
        conn.commit()
        conn.close()
        admin_ids.discard(target)
        bot.send_message(user_id, f"{target} adminlikten kaldirildi.")
    except ValueError:
        bot.send_message(user_id, "Gecersiz ID.")


@bot.message_handler(commands=['userinfo'])
def cmd_user_info(message):
    user_id = message.from_user.id
    if user_id not in admin_ids:
        return
    parts = message.text.split()
    if len(parts) < 2:
        bot.send_message(user_id, "Kullanim: /userinfo [id]")
        return
    try:
        target = int(parts[1])
        conn = db_connect()
        c = conn.cursor()
        c.execute('SELECT first_name, username, join_date, last_active FROM active_users WHERE user_id=?', (target,))
        row = c.fetchone()
        c.execute('SELECT COUNT(*) FROM user_files WHERE user_id=?', (target,))
        fcount = c.fetchone()[0]
        conn.close()
        if not row:
            bot.send_message(user_id, "Kullanici bulunamadi.")
            return
        fname, uname, join, last = row
        running_count = sum(1 for fn, ft, st in user_files.get(target, []) if is_bot_running(target, fn))
        text = (
            f"<b>Kullanici Bilgisi</b>\n\n"
            f"ID: <code>{target}</code>\n"
            f"Ad: {fname}\n"
            f"Kullanici Adi: @{uname}\n"
            f"Katilim: {join}\n"
            f"Son Aktif: {last}\n"
            f"Dogrulandi: {'Evet' if target in verified_users else 'Hayir'}\n"
            f"Admin: {'Evet' if target in admin_ids else 'Hayir'}\n"
            f"Banlandi: {'Evet' if target in banned_users else 'Hayir'}\n"
            f"Dosya: {fcount}\n"
            f"Calisan Bot: {running_count}"
        )
        bot.send_message(user_id, text, reply_markup=create_admin_user_keyboard(target, target in banned_users))
    except ValueError:
        bot.send_message(user_id, "Gecersiz ID.")


@bot.message_handler(commands=['stopall'])
def cmd_stop_all(message):
    user_id = message.from_user.id
    if user_id not in admin_ids:
        return
    stopped = 0
    for key, info in list(bot_scripts.items()):
        try:
            proc = info.get('process')
            if proc and proc.poll() is None:
                proc.terminate()
                stopped += 1
        except Exception:
            pass
    bot_scripts.clear()
    bot.send_message(user_id, f"{stopped} bot durduruldu.")


@bot.message_handler(commands=['restartall'])
def cmd_restart_all(message):
    user_id = message.from_user.id
    if user_id not in admin_ids:
        return
    restarted = 0
    for uid, files in user_files.items():
        for fn, ft, st in files:
            if st == 'approved':
                fp = os.path.join(get_user_folder(uid), fn)
                if os.path.exists(fp):
                    run_bot(uid, fn, fp, ft, notify_on_crash=False)
                    restarted += 1
    bot.send_message(user_id, f"{restarted} bot yeniden baslatildi.")


@bot.message_handler(commands=['sysstats'])
def cmd_sys_stats(message):
    user_id = message.from_user.id
    if user_id not in admin_ids:
        return
    lines = [
        f"<b>Sunucu Durumu</b>\n",
        f"OS: {platform.system()} {platform.release()}",
        f"Python: {platform.python_version()}",
        f"Uptime: {get_uptime()}",
    ]
    if PSUTIL_AVAILABLE:
        try:
            cpu = psutil.cpu_percent(interval=1)
            ram = psutil.virtual_memory()
            disk = psutil.disk_usage('/')
            lines += [
                f"CPU: {cpu}%",
                f"RAM: {ram.used // 1024 // 1024}MB / {ram.total // 1024 // 1024}MB ({ram.percent}%)",
                f"Disk: {disk.used // 1024 ** 3}GB / {disk.total // 1024 ** 3}GB ({disk.percent}%)"
            ]
        except Exception as e:
            lines.append(f"Sistem bilgisi hatasi: {e}")
    else:
        lines.append("(psutil yuklu degil, detayli bilgi yok)")
    bot.send_message(user_id, '\n'.join(lines))


@bot.message_handler(commands=['broadcast'])
def cmd_broadcast_prompt(message):
    user_id = message.from_user.id
    if user_id not in admin_ids:
        return
    user_states[user_id] = 'awaiting_broadcast'
    bot.send_message(user_id, f"Yayinlanacak mesaji gonderin ({len(active_users)} kullaniciya gidecek):")


def do_broadcast(admin_id, text):
    all_users = list(active_users)
    sent = 0
    failed = 0
    for uid in all_users:
        try:
            bot.send_message(uid, f"<b>Duyuru</b>\n\n{text}")
            sent += 1
            time.sleep(0.05)
        except Exception:
            failed += 1
    bot.send_message(admin_id, f"Yayin tamamlandi.\nGonderildi: {sent}\nBasarisiz: {failed}")


@bot.message_handler(func=lambda m: True)
def handle_messages(message):
    user_id = message.from_user.id
    text = message.text
    if not text:
        return
    if user_id in banned_users:
        bot.send_message(user_id, "Hesabiniz banlandi.")
        return
    state = user_states.get(user_id)
    if state == 'awaiting_broadcast' and user_id in admin_ids:
        del user_states[user_id]
        bot.send_message(user_id, f"Yayin baslatiyor...")
        threading.Thread(target=do_broadcast, args=(user_id, text), daemon=True).start()
        return
    if user_id not in verified_users and user_id not in admin_ids:
        cmd_start(message)
        return
    upper = text.upper()
    if 'YUKLE' in upper or 'GONDER' in upper:
        handle_upload(message)
    elif 'DOSYALARIM' in upper or 'ARSIV' in upper:
        handle_my_files(message)
    elif 'HIZ' in upper:
        handle_speed(message)
    elif 'ISTATISTIK' in upper or 'ANALIZ' in upper or 'VERI' in upper:
        handle_stats(message)
    elif 'ONAYLAR' in upper and user_id in admin_ids:
        handle_pending_approvals(message)
    elif 'KULLANICILAR' in upper and user_id in admin_ids:
        handle_user_list(message)
    elif 'YAYINLA' in upper and user_id in admin_ids:
        user_states[user_id] = 'awaiting_broadcast'
        bot.send_message(user_id, f"Yayinlanacak mesaji gonderin ({len(active_users)} kullaniciya):")
    elif 'YENILE' in upper or 'ANA MENU' in upper or 'GERI' in upper:
        show_main_menu(message)
    elif upper.strip() == 'BASLAT':
        handle_action_start(message)
    elif upper.strip() == 'DURDUR':
        handle_action_stop(message)
    elif upper.strip() == 'YENIDEN BASLAT':
        handle_action_restart(message)
    elif upper.strip() == 'SIL':
        handle_action_delete(message)
    elif upper.strip() == 'LOGLAR':
        handle_action_logs(message)
    else:
        files = user_files.get(user_id, [])
        for fn, ft, st in files:
            display = fn[:18] + '...' if len(fn) > 18 else fn
            if text.strip() == display:
                running = is_bot_running(user_id, fn) if st == 'approved' else False
                key = f"{user_id}_{fn}"
                if st == 'pending':
                    msg = f"<b>{fn}</b>\nDurum: Onay bekleniyor"
                elif st == 'rejected':
                    msg = f"<b>{fn}</b>\nDurum: Reddedildi"
                elif st == 'approved':
                    crash_count = bot_scripts.get(key, {}).get('crash_count', 0)
                    start_time = bot_scripts.get(key, {}).get('start_time')
                    uptime_str = ''
                    if start_time and running:
                        delta = datetime.now() - start_time
                        uptime_str = f"\nCalısma: {str(delta).split('.')[0]}"
                    msg = (
                        f"<b>{fn}</b>\n"
                        f"Durum: {'Calisiyor' if running else 'Durdu'}\n"
                        f"Tip: {ft.upper()}"
                        f"{uptime_str}\n"
                        f"Kilitlenme: {crash_count}"
                    )
                else:
                    msg = f"<b>{fn}</b>"
                bot.send_message(user_id, msg, reply_markup=create_file_control_keyboard(st, running))
                return
        bot.send_message(user_id, "Bilinmeyen komut. /start yazabilirsiniz.",
                         reply_markup=create_main_keyboard(user_id))


def show_main_menu(message):
    user_id = message.from_user.id
    user_name = message.from_user.first_name
    register_user(user_id, user_name, message.from_user.username)
    if user_id == OWNER_ID:
        role = "Sahip"
    elif user_id in admin_ids:
        role = "Admin"
    else:
        role = "Kullanici"
    files = get_user_file_count(user_id)
    running_count = sum(1 for fn, ft, st in user_files.get(user_id, []) if is_bot_running(user_id, fn))
    text = (
        f"<b>Ana Menu</b>\n\n"
        f"Merhaba <b>{user_name}</b>\n"
        f"Rol: {role}\n"
        f"Dosya: {files}/{FILE_LIMIT_PER_USER}\n"
        f"Calisan Bot: {running_count}\n\n"
        f"Yapimci: @ZytrenixPY\n"
        f"Kanal: https://t.me/+-D4Ina5RO2w5ZmY0"
    )
    bot.send_message(user_id, text, reply_markup=create_main_keyboard(user_id))


def handle_upload(message):
    user_id = message.from_user.id
    count = get_user_file_count(user_id)
    if count >= FILE_LIMIT_PER_USER:
        bot.send_message(user_id, f"Dosya limitiniz doldu ({count}/{FILE_LIMIT_PER_USER}).",
                         reply_markup=create_main_keyboard(user_id))
        return
    bot.send_message(user_id,
        f"Desteklenen: .py .js .zip\n"
        f"Max: {MAX_FILE_SIZE_MB}MB\n"
        f"Limit: {count}/{FILE_LIMIT_PER_USER}\n"
        f"requirements.txt destekleniyor.\n\n"
        f"Dosyanizi gonderin:")


def handle_my_files(message):
    user_id = message.from_user.id
    files = user_files.get(user_id, [])
    if not files:
        bot.send_message(user_id, "Henuz dosya yuklemediniz.", reply_markup=create_main_keyboard(user_id))
        return
    lines = [f"<b>Dosyalariniz ({len(files)})</b>\n"]
    for fn, ft, st in files:
        if st == 'approved':
            durum = 'Calisiyor' if is_bot_running(user_id, fn) else 'Durdu'
        elif st == 'pending':
            durum = 'Bekleniyor'
        else:
            durum = 'Reddedildi'
        lines.append(f"<code>{fn}</code> | {ft.upper()} | {durum}")
    bot.send_message(user_id, '\n'.join(lines), reply_markup=create_files_keyboard(user_id))


def handle_user_list(message):
    user_id = message.from_user.id
    if user_id not in admin_ids:
        return
    try:
        conn = db_connect()
        c = conn.cursor()
        c.execute('SELECT user_id, first_name, username, last_active FROM active_users ORDER BY last_active DESC LIMIT 20')
        rows = c.fetchall()
        conn.close()
    except Exception:
        bot.send_message(user_id, "Kullanici listesi alinamadi.")
        return
    if not rows:
        bot.send_message(user_id, "Henuz kullanici yok.")
        return
    lines = ["<b>Son 20 Kullanici</b>\n"]
    for uid, fname, uname, last in rows:
        b = " [B]" if uid in banned_users else ""
        a = " [A]" if uid in admin_ids else ""
        lines.append(f"<code>{uid}</code> {fname} @{uname}{a}{b}")
    lines.append(f"\nToplam: {len(active_users)} | Banlanan: {len(banned_users)}")
    bot.send_message(user_id, '\n'.join(lines))


def handle_action_start(message):
    user_id = message.from_user.id
    fn, ft, st = get_active_file(user_id)
    if not fn or st != 'approved':
        bot.send_message(user_id, "Baslatilabilecek onaylanmis dosya yok.")
        return
    if is_bot_running(user_id, fn):
        bot.send_message(user_id, f"{fn} zaten calisiyor.")
        return
    fp = os.path.join(get_user_folder(user_id), fn)
    if not os.path.exists(fp):
        bot.send_message(user_id, f"Dosya bulunamadi: {fn}")
        return
    msg = bot.send_message(user_id, f"{fn} baslatiliyor...")
    run_bot(user_id, fn, fp, ft)
    time.sleep(2)
    if is_bot_running(user_id, fn):
        bot.edit_message_text(f"{fn} baslatildi.",
            chat_id=msg.chat.id, message_id=msg.message_id,
            reply_markup=create_file_control_keyboard('approved', True))
    else:
        bot.edit_message_text(f"{fn} baslatilirken sorun olustu. LOGLAR tusuna basin.",
            chat_id=msg.chat.id, message_id=msg.message_id)


def handle_action_stop(message):
    user_id = message.from_user.id
    fn, ft, st = get_running_file(user_id)
    if not fn:
        bot.send_message(user_id, "Durdurulacak calisan bot yok.")
        return
    key = f"{user_id}_{fn}"
    try:
        bot_scripts[key]['process'].terminate()
        time.sleep(1)
        if key in bot_scripts:
            del bot_scripts[key]
        bot.send_message(user_id, f"{fn} durduruldu.", reply_markup=create_file_control_keyboard('approved', False))
    except Exception as e:
        bot.send_message(user_id, f"Durdurma hatasi: {str(e)[:100]}")


def handle_action_restart(message):
    user_id = message.from_user.id
    fn, ft, st = get_active_file(user_id)
    if not fn or st != 'approved':
        bot.send_message(user_id, "Yeniden baslatilacak onaylanmis dosya yok.")
        return
    key = f"{user_id}_{fn}"
    if key in bot_scripts:
        try:
            bot_scripts[key]['process'].terminate()
            time.sleep(1)
        except Exception:
            pass
    fp = os.path.join(get_user_folder(user_id), fn)
    run_bot(user_id, fn, fp, ft)
    time.sleep(2)
    bot.send_message(user_id, f"{fn} yeniden baslatildi.",
                     reply_markup=create_file_control_keyboard('approved', True))


def handle_action_delete(message):
    user_id = message.from_user.id
    fn, ft, st = get_active_file(user_id)
    if not fn:
        files = user_files.get(user_id, [])
        if not files:
            bot.send_message(user_id, "Silinecek dosya yok.")
            return
        fn, ft, st = files[-1]
    key = f"{user_id}_{fn}"
    if key in bot_scripts:
        try:
            bot_scripts[key]['process'].terminate()
            time.sleep(1)
            del bot_scripts[key]
        except Exception:
            pass
    fp = os.path.join(get_user_folder(user_id), fn)
    try:
        if os.path.exists(fp):
            os.remove(fp)
        conn = db_connect()
        c = conn.cursor()
        c.execute('DELETE FROM user_files WHERE user_id=? AND file_name=?', (user_id, fn))
        conn.commit()
        conn.close()
        if user_id in user_files:
            user_files[user_id] = [(f, ft2, s) for f, ft2, s in user_files[user_id] if f != fn]
        log_fp = os.path.join(LOGS_DIR, f"{user_id}_{fn}.log")
        if os.path.exists(log_fp):
            os.remove(log_fp)
        bot.send_message(user_id, f"{fn} silindi.", reply_markup=create_main_keyboard(user_id))
    except Exception as e:
        bot.send_message(user_id, f"Silme hatasi: {str(e)[:100]}")


def handle_action_logs(message):
    user_id = message.from_user.id
    fn, ft, st = get_active_file(user_id)
    if not fn:
        bot.send_message(user_id, "Aktif bot yok.")
        return
    log_path = os.path.join(LOGS_DIR, f"{user_id}_{fn}.log")
    if os.path.exists(log_path):
        with open(log_path, 'r', encoding='utf-8', errors='replace') as f:
            lines = f.readlines()
        last = ''.join(lines[-40:]).strip()
        if last:
            bot.send_message(user_id, f"<b>Son Loglar - {fn}</b>\n\n<pre>{last[:3500]}</pre>")
        else:
            bot.send_message(user_id, "Log dosyasi bos.")
    else:
        key = f"{user_id}_{fn}"
        if key in bot_scripts:
            start = bot_scripts[key].get('start_time')
            bot.send_message(user_id, f"{fn} calisiyor.\nBaslangic: {start}")
        else:
            bot.send_message(user_id, "Log bulunamadi.")


def handle_speed(message):
    user_id = message.from_user.id
    t0 = time.time()
    time.sleep(0.03)
    ms = round((time.time() - t0) * 1000, 2)
    running = sum(1 for s in bot_scripts.values() if s['process'].poll() is None)
    durum = "Cok Hizli" if ms < 100 else "Hizli" if ms < 300 else "Normal" if ms < 600 else "Yavas"
    bot.send_message(user_id,
        f"<b>Hiz Testi</b>\n\n"
        f"Yanit: {ms} ms ({durum})\n"
        f"Uptime: {get_uptime()}\n"
        f"Aktif Kullanici: {len(active_users)}\n"
        f"Calisan Bot: {running}\n"
        f"Toplam Dosya: {sum(len(f) for f in user_files.values())}")


def handle_stats(message):
    user_id = message.from_user.id
    total_files = sum(len(f) for f in user_files.values())
    running = sum(1 for s in bot_scripts.values() if s['process'].poll() is None)
    try:
        conn = db_connect()
        c = conn.cursor()
        c.execute("SELECT COUNT(*) FROM user_files WHERE DATE(upload_time) = DATE('now')")
        today = c.fetchone()[0]
        c.execute("SELECT COUNT(*) FROM user_files WHERE status='approved'")
        approved_count = c.fetchone()[0]
        c.execute("SELECT COUNT(*) FROM user_files WHERE status='pending'")
        pending_count_db = c.fetchone()[0]
        conn.close()
    except Exception:
        today = 0
        approved_count = 0
        pending_count_db = len(pending_approvals)
    bot.send_message(user_id,
        f"<b>Istatistikler</b>\n\n"
        f"Kullanici: {len(active_users)}\n"
        f"Dogrulanan: {len(verified_users)}\n"
        f"Banlanan: {len(banned_users)}\n"
        f"Aktif Dosya: {total_files}\n"
        f"Onaylanan: {approved_count}\n"
        f"Bekleyen (DB): {pending_count_db}\n"
        f"Calisan Bot: {running}\n"
        f"Bekleyen Onay: {len(pending_approvals)}\n"
        f"Bugunki Yukleme: {today}\n"
        f"Uptime: {get_uptime()}")


def handle_pending_approvals(message):
    user_id = message.from_user.id
    if user_id not in admin_ids:
        return
    if not pending_approvals:
        bot.send_message(user_id, "Bekleyen onay yok.")
        return
    lines = [f"<b>Bekleyen Onaylar ({len(pending_approvals)})</b>\n"]
    for fid, info in list(pending_approvals.items())[:10]:
        lines.append(
            f"{info['user_name']} (<code>{info['user_id']}</code>) | "
            f"<code>{info['file_name']}</code> | "
            f"{info['file_type'].upper()} | "
            f"{info['upload_time'].strftime('%d.%m %H:%M')}"
        )
    if len(pending_approvals) > 10:
        lines.append(f"... ve {len(pending_approvals) - 10} daha.")
    bot.send_message(user_id, '\n'.join(lines))


@bot.message_handler(content_types=['document'])
def handle_document(message):
    user_id = message.from_user.id
    if user_id in banned_users:
        return
    if user_id not in verified_users and user_id not in admin_ids:
        bot.send_message(user_id, "Once kanal uyeligini dogrula. /start")
        return
    doc = message.document
    fn = doc.file_name
    if not fn:
        bot.reply_to(message, "Dosya adi yok.")
        return
    ext = os.path.splitext(fn)[1].lower()
    if ext not in ['.py', '.js', '.zip']:
        bot.reply_to(message, "Sadece .py, .js, .zip kabul edilir.")
        return
    if get_user_file_count(user_id) >= FILE_LIMIT_PER_USER:
        bot.reply_to(message, f"Dosya limitiniz doldu ({FILE_LIMIT_PER_USER}/{FILE_LIMIT_PER_USER}).")
        return
    if doc.file_size > MAX_FILE_SIZE_MB * 1024 * 1024:
        bot.reply_to(message, f"Max dosya boyutu {MAX_FILE_SIZE_MB}MB.")
        return
    try:
        msg = bot.reply_to(message, f"Yukleniyor: <code>{fn}</code>")
        file_info = bot.get_file(doc.file_id)
        data = bot.download_file(file_info.file_path)
        user_folder = get_user_folder(user_id)
        if ext == '.zip':
            bot.edit_message_text("ZIP aciliyor...", chat_id=msg.chat.id, message_id=msg.message_id)
            handle_zip(data, fn, message, user_id, user_folder)
        else:
            fp = os.path.join(user_folder, fn)
            with open(fp, 'wb') as f:
                f.write(data)
            ft = 'py' if ext == '.py' else 'js'
            if save_user_file(user_id, fn, ft, 'pending'):
                increment_stat('total_uploads')
                fid = f"{user_id}_{fn}_{int(time.time())}"
                pending_approvals[fid] = {
                    'user_id': user_id,
                    'user_name': message.from_user.first_name,
                    'file_name': fn,
                    'file_type': ft,
                    'file_path': fp,
                    'upload_time': datetime.now()
                }
                admin_text = (
                    f"Yeni Dosya\n"
                    f"Kullanici: {message.from_user.first_name} (<code>{user_id}</code>)\n"
                    f"Dosya: <code>{fn}</code>\n"
                    f"Tip: {ft.upper()}"
                )
                try:
                    with open(fp, 'rb') as f:
                        bot.send_document(ADMIN_ID, f, caption=admin_text,
                                          reply_markup=create_approval_keyboard(fid))
                except Exception:
                    bot.send_message(ADMIN_ID, admin_text, reply_markup=create_approval_keyboard(fid))
                bot.edit_message_text(f"<code>{fn}</code> yuklendi. Admin onayi bekleniyor.",
                    chat_id=msg.chat.id, message_id=msg.message_id)
            else:
                bot.edit_message_text("Kayit sirasinda hata olustu.", chat_id=msg.chat.id, message_id=msg.message_id)
    except Exception as e:
        logger.error(f"Dosya yukleme hatasi: {e}", exc_info=True)
        bot.reply_to(message, f"Hata: {str(e)[:100]}")


def handle_zip(data, zip_name, message, user_id, user_folder):
    temp_dir = None
    try:
        temp_dir = tempfile.mkdtemp(prefix=f"zip_{user_id}_")
        zip_path = os.path.join(temp_dir, zip_name)
        with open(zip_path, 'wb') as f:
            f.write(data)
        with zipfile.ZipFile(zip_path, 'r') as z:
            z.extractall(temp_dir)
        all_files = []
        for root, dirs, files in os.walk(temp_dir):
            for file in files:
                all_files.append(os.path.relpath(os.path.join(root, file), temp_dir))
        py_files = [f for f in all_files if f.lower().endswith('.py')]
        js_files = [f for f in all_files if f.lower().endswith('.js')]
        main_script = None
        file_type = None
        for name in ['main.py', 'bot.py', 'app.py', 'index.py']:
            matches = [f for f in py_files if os.path.basename(f) == name]
            if matches:
                main_script = matches[0]; file_type = 'py'; break
        if not main_script:
            for name in ['index.js', 'main.js', 'bot.js', 'app.js']:
                matches = [f for f in js_files if os.path.basename(f) == name]
                if matches:
                    main_script = matches[0]; file_type = 'js'; break
        if not main_script:
            if py_files:
                main_script = py_files[0]; file_type = 'py'
            elif js_files:
                main_script = js_files[0]; file_type = 'js'
        if not main_script:
            bot.reply_to(message, "ZIP icinde .py veya .js dosyasi bulunamadi.")
            return
        for item in os.listdir(temp_dir):
            src = os.path.join(temp_dir, item)
            dst = os.path.join(user_folder, item)
            if os.path.exists(dst):
                try:
                    os.remove(dst) if os.path.isfile(dst) else shutil.rmtree(dst)
                except Exception:
                    pass
            try:
                shutil.copy2(src, dst) if os.path.isfile(src) else shutil.copytree(src, dst)
            except Exception as e:
                logger.error(f"Kopyalama hatasi {item}: {e}")
        entry_name = os.path.basename(main_script)
        if save_user_file(user_id, entry_name, file_type, 'pending'):
            increment_stat('total_uploads')
            fp = os.path.join(user_folder, entry_name)
            fid = f"{user_id}_{entry_name}_{int(time.time())}"
            pending_approvals[fid] = {
                'user_id': user_id,
                'user_name': message.from_user.first_name,
                'file_name': entry_name,
                'file_type': file_type,
                'file_path': fp,
                'upload_time': datetime.now()
            }
            admin_text = (
                f"Yeni ZIP\n"
                f"Kullanici: {message.from_user.first_name} (<code>{user_id}</code>)\n"
                f"Ana Script: <code>{entry_name}</code>\n"
                f"Tip: {file_type.upper()}\n"
                f"ZIP: {zip_name}"
            )
            try:
                with open(fp, 'rb') as f:
                    bot.send_document(ADMIN_ID, f, caption=admin_text,
                                      reply_markup=create_approval_keyboard(fid))
            except Exception:
                bot.send_message(ADMIN_ID, admin_text, reply_markup=create_approval_keyboard(fid))
            bot.reply_to(message,
                f"ZIP acildi.\nAna script: <code>{entry_name}</code>\nAdmin onayi bekleniyor.")
        else:
            bot.reply_to(message, "Kayit sirasinda hata olustu.")
    except zipfile.BadZipFile:
        bot.reply_to(message, "Gecersiz ZIP dosyasi.")
    except Exception as e:
        logger.error(f"ZIP isleme hatasi: {e}", exc_info=True)
        bot.reply_to(message, f"ZIP hatasi: {str(e)[:100]}")
    finally:
        if temp_dir and os.path.exists(temp_dir):
            try:
                shutil.rmtree(temp_dir)
            except Exception:
                pass


def cleanup():
    for key, info in list(bot_scripts.items()):
        try:
            proc = info.get('process')
            if proc and proc.poll() is None:
                proc.terminate()
        except Exception:
            pass
    bot_scripts.clear()


atexit.register(cleanup)

if __name__ == '__main__':
    try:
        info = bot.get_me()
        logger.info(f"Bot basladi: @{info.username} | ID: {info.id} | Python {platform.python_version()}")
    except Exception as e:
        logger.error(f"Baglanti hatasi: {e}")
        sys.exit(1)
    while True:
        try:
            bot.polling(none_stop=True, interval=1, timeout=30)
        except Exception as e:
            logger.critical(f"Kritik hata: {e}")
            logger.info("10 saniye sonra yeniden baslatiliyor...")
            time.sleep(10)
