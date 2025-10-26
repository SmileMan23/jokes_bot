"""
Телеграм бот для караоке-бара с системой очереди песен
Версия: 2.2 - Улучшенная версия с автообработкой и rate limiting
"""

import sqlite3
import logging
from datetime import datetime, timedelta
from typing import List, Dict, Optional
from telegram import Update, ReplyKeyboardMarkup, ReplyKeyboardRemove, InlineKeyboardMarkup, InlineKeyboardButton, KeyboardButton
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ConversationHandler,
    ContextTypes,
    CallbackQueryHandler,
    filters
)

# ============================================================================
# КОНФИГУРАЦИЯ - ИЗМЕНИТЕ ЭТИ ЗНАЧЕНИЯ
# ============================================================================

BOT_TOKEN = "8441959922:AAG0tLNrgYK_oL7ROQCqp52x15baYAnM2Ds"  # Получите от @BotFather
DJ_PASSWORD = "dj2024"  # Пароль для DJ (измените!)
DJ_USER_IDS = []  # Telegram ID DJ'ев, например: [123456789, 987654321]
CLIENT_PIN = "123"  # PIN-код для клиентов (меняйте ежедневно)
TOTAL_TABLES = 12  # Количество столиков в баре

# Причины отмены песен
CANCEL_REASONS = [
    "Данной песни нет в базе",
    "Песня недоступна для заказа",
    "Данная песня уже была заказана"
]

# Rate Limiting настройки
RATE_LIMIT_SONG_ORDER = 3  # Максимум заказов песен за период
RATE_LIMIT_PERIOD = 300  # Период в секундах (5 минут)
RATE_LIMIT_COMMANDS = 10  # Максимум команд за период
RATE_LIMIT_COMMAND_PERIOD = 60  # Период для команд (1 минута)

# ============================================================================
# НАСТРОЙКА ЛОГИРОВАНИЯ
# ============================================================================

logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# ============================================================================
# КОНСТАНТЫ ДЛЯ СОСТОЯНИЙ РАЗГОВОРА
# ============================================================================

ENTERING_PIN, CHOOSING_TABLE, ENTERING_SONG, CHANGING_TABLE = range(4)

# ============================================================================
# RATE LIMITING
# ============================================================================

class RateLimiter:
    def __init__(self):
        self.song_orders = {}  # {user_id: [timestamps]}
        self.commands = {}  # {user_id: [timestamps]}
    
    def check_song_order(self, user_id: int) -> bool:
        """Проверить можно ли заказать песню"""
        now = datetime.now()
        
        if user_id not in self.song_orders:
            self.song_orders[user_id] = []
        
        # Убираем старые записи
        self.song_orders[user_id] = [
            ts for ts in self.song_orders[user_id]
            if now - ts < timedelta(seconds=RATE_LIMIT_PERIOD)
        ]
        
        # Проверяем лимит
        if len(self.song_orders[user_id]) >= RATE_LIMIT_SONG_ORDER:
            return False
        
        self.song_orders[user_id].append(now)
        return True
    
    def check_command(self, user_id: int) -> bool:
        """Проверить можно ли выполнить команду"""
        now = datetime.now()
        
        if user_id not in self.commands:
            self.commands[user_id] = []
        
        # Убираем старые записи
        self.commands[user_id] = [
            ts for ts in self.commands[user_id]
            if now - ts < timedelta(seconds=RATE_LIMIT_COMMAND_PERIOD)
        ]
        
        # Проверяем лимит
        if len(self.commands[user_id]) >= RATE_LIMIT_COMMANDS:
            return False
        
        self.commands[user_id].append(now)
        return True
    
    def get_wait_time_song(self, user_id: int) -> int:
        """Получить время ожидания для заказа песни"""
        if user_id not in self.song_orders or not self.song_orders[user_id]:
            return 0
        
        oldest = min(self.song_orders[user_id])
        wait_until = oldest + timedelta(seconds=RATE_LIMIT_PERIOD)
        wait_seconds = (wait_until - datetime.now()).total_seconds()
        
        return max(0, int(wait_seconds))
    
    def get_wait_time_command(self, user_id: int) -> int:
        """Получить время ожидания для команды"""
        if user_id not in self.commands or not self.commands[user_id]:
            return 0
        
        oldest = min(self.commands[user_id])
        wait_until = oldest + timedelta(seconds=RATE_LIMIT_COMMAND_PERIOD)
        wait_seconds = (wait_until - datetime.now()).total_seconds()
        
        return max(0, int(wait_seconds))

rate_limiter = RateLimiter()

# ============================================================================
# КЛАВИАТУРЫ
# ============================================================================

def get_client_keyboard():
    """Клавиатура для клиента"""
    keyboard = [
        [KeyboardButton("🎵 Заказать песню"), KeyboardButton("📋 Мои песни")],
        [KeyboardButton("🔄 Сменить столик"), KeyboardButton("ℹ️ Помощь")]
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

def get_dj_keyboard():
    """Клавиатура для DJ"""
    keyboard = [
        [KeyboardButton("⏳ Новые заказы"), KeyboardButton("📋 Очередь")],
        [KeyboardButton("📊 Статистика"), KeyboardButton("ℹ️ Помощь")]
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

# ============================================================================
# РАБОТА С БАЗОЙ ДАННЫХ
# ============================================================================

class Database:
    def __init__(self, db_name="karaoke.db"):
        self.db_name = db_name
        self.init_db()
    
    def get_connection(self):
        """Создает подключение к базе данных"""
        return sqlite3.connect(self.db_name)
    
    def init_db(self):
        """Инициализация базы данных"""
        conn = self.get_connection()
        cursor = conn.cursor()
        
        # Таблица пользователей
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                role TEXT,
                table_number INTEGER,
                registered_at TIMESTAMP
            )
        ''')
        
        # Таблица заказов песен с новым статусом
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS song_orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                table_number INTEGER,
                song_name TEXT,
                status TEXT DEFAULT 'pending',
                ordered_at TIMESTAMP,
                approved_at TIMESTAMP,
                completed_at TIMESTAMP,
                cancel_reason TEXT,
                FOREIGN KEY (user_id) REFERENCES users (user_id)
            )
        ''')
        
        conn.commit()
        conn.close()
        logger.info("База данных инициализирована")
    
    def register_user(self, user_id: int, username: str, role: str, table_number: int = None):
        """Регистрация пользователя"""
        conn = self.get_connection()
        cursor = conn.cursor()
        
        cursor.execute('''
            INSERT OR REPLACE INTO users (user_id, username, role, table_number, registered_at)
            VALUES (?, ?, ?, ?, ?)
        ''', (user_id, username, role, table_number, datetime.now()))
        
        conn.commit()
        conn.close()
    
    def update_user_table(self, user_id: int, table_number: int):
        """Обновить столик пользователя"""
        conn = self.get_connection()
        cursor = conn.cursor()
        
        cursor.execute('''
            UPDATE users SET table_number = ? WHERE user_id = ?
        ''', (table_number, user_id))
        
        conn.commit()
        conn.close()
    
    def get_user(self, user_id: int) -> Optional[Dict]:
        """Получить данные пользователя"""
        conn = self.get_connection()
        cursor = conn.cursor()
        
        cursor.execute('SELECT * FROM users WHERE user_id = ?', (user_id,))
        row = cursor.fetchone()
        conn.close()
        
        if row:
            return {
                'user_id': row[0],
                'username': row[1],
                'role': row[2],
                'table_number': row[3],
                'registered_at': row[4]
            }
        return None
    
    def get_all_djs(self) -> List[int]:
        """Получить список всех DJ"""
        conn = self.get_connection()
        cursor = conn.cursor()
        
        cursor.execute('SELECT user_id FROM users WHERE role = ?', ('dj',))
        rows = cursor.fetchall()
        conn.close()
        
        return [row[0] for row in rows]
    
    def add_song_order(self, user_id: int, table_number: int, song_name: str) -> int:
        """Добавить заказ песни"""
        conn = self.get_connection()
        cursor = conn.cursor()
        
        cursor.execute('''
            INSERT INTO song_orders (user_id, table_number, song_name, ordered_at)
            VALUES (?, ?, ?, ?)
        ''', (user_id, table_number, song_name, datetime.now()))
        
        order_id = cursor.lastrowid
        conn.commit()
        conn.close()
        
        return order_id
    
    def get_pending_orders(self) -> List[Dict]:
        """Получить все заказы ожидающие одобрения DJ"""
        conn = self.get_connection()
        cursor = conn.cursor()
        
        cursor.execute('''
            SELECT id, user_id, table_number, song_name, ordered_at
            FROM song_orders
            WHERE status = 'pending'
            ORDER BY ordered_at
        ''')
        
        orders = cursor.fetchall()
        conn.close()
        
        return [
            {
                'id': o[0],
                'user_id': o[1],
                'table_number': o[2],
                'song_name': o[3],
                'ordered_at': o[4]
            }
            for o in orders
        ]
    
    def get_queue(self) -> List[Dict]:
        """Получить очередь одобренных песен с Round-Robin алгоритмом"""
        conn = self.get_connection()
        cursor = conn.cursor()
        
        # Получаем все одобренные песни
        cursor.execute('''
            SELECT id, user_id, table_number, song_name, approved_at
            FROM song_orders
            WHERE status = 'approved'
            ORDER BY approved_at
        ''')
        
        songs = cursor.fetchall()
        conn.close()
        
        if not songs:
            return []
        
        # Преобразуем в словари
        songs_list = [
            {
                'id': s[0],
                'user_id': s[1],
                'table_number': s[2],
                'song_name': s[3],
                'approved_at': s[4]
            }
            for s in songs
        ]
        
        # Группируем песни по столикам
        tables_songs = {}
        for song in songs_list:
            table = song['table_number']
            if table not in tables_songs:
                tables_songs[table] = []
            tables_songs[table].append(song)
        
        # Применяем Round-Robin алгоритм
        queue = []
        max_songs = max(len(songs) for songs in tables_songs.values())
        
        for round_num in range(max_songs):
            for table in sorted(tables_songs.keys()):
                if round_num < len(tables_songs[table]):
                    queue.append(tables_songs[table][round_num])
        
        return queue
    
    def get_user_pending_songs(self, user_id: int) -> List[Dict]:
        """Получить ожидающие одобрения песни пользователя"""
        conn = self.get_connection()
        cursor = conn.cursor()
        
        cursor.execute('''
            SELECT id, song_name, ordered_at
            FROM song_orders
            WHERE user_id = ? AND status = 'pending'
            ORDER BY ordered_at
        ''', (user_id,))
        
        songs = cursor.fetchall()
        conn.close()
        
        return [
            {
                'id': s[0],
                'song_name': s[1],
                'ordered_at': s[2]
            }
            for s in songs
        ]
    
    def get_user_queue_songs(self, user_id: int) -> List[Dict]:
        """Получить песни пользователя в очереди"""
        queue = self.get_queue()
        user_songs = []
        
        for index, song in enumerate(queue, 1):
            if song['user_id'] == user_id:
                user_songs.append({
                    'position': index,
                    'song_name': song['song_name'],
                    'id': song['id']
                })
        
        return user_songs
    
    def update_song_status(self, order_id: int, status: str, cancel_reason: str = None):
        """Обновить статус песни"""
        conn = self.get_connection()
        cursor = conn.cursor()
        
        if status == 'approved':
            cursor.execute('''
                UPDATE song_orders
                SET status = ?, approved_at = ?
                WHERE id = ?
            ''', (status, datetime.now(), order_id))
        elif status == 'completed':
            cursor.execute('''
                UPDATE song_orders
                SET status = ?, completed_at = ?
                WHERE id = ?
            ''', (status, datetime.now(), order_id))
        elif status == 'cancelled':
            cursor.execute('''
                UPDATE song_orders
                SET status = ?, cancel_reason = ?, completed_at = ?
                WHERE id = ?
            ''', (status, cancel_reason, datetime.now(), order_id))
        else:
            cursor.execute('''
                UPDATE song_orders
                SET status = ?
                WHERE id = ?
            ''', (status, order_id))
        
        conn.commit()
        conn.close()
    
    def get_song_order(self, order_id: int) -> Optional[Dict]:
        """Получить информацию о заказе"""
        conn = self.get_connection()
        cursor = conn.cursor()
        
        cursor.execute('SELECT * FROM song_orders WHERE id = ?', (order_id,))
        row = cursor.fetchone()
        conn.close()
        
        if row:
            return {
                'id': row[0],
                'user_id': row[1],
                'table_number': row[2],
                'song_name': row[3],
                'status': row[4],
                'ordered_at': row[5],
                'approved_at': row[6],
                'completed_at': row[7],
                'cancel_reason': row[8]
            }
        return None
    
    def get_stats(self) -> Dict:
        """Получить статистику"""
        conn = self.get_connection()
        cursor = conn.cursor()
        
        # Ожидающие одобрения
        cursor.execute('SELECT COUNT(*) FROM song_orders WHERE status = ?', ('pending',))
        pending_count = cursor.fetchone()[0]
        
        # В очереди
        cursor.execute('SELECT COUNT(*) FROM song_orders WHERE status = ?', ('approved',))
        approved_count = cursor.fetchone()[0]
        
        # Исполнено сегодня
        cursor.execute('''
            SELECT COUNT(*) FROM song_orders 
            WHERE status = 'completed' 
            AND DATE(completed_at) = DATE('now')
        ''')
        completed_today = cursor.fetchone()[0]
        
        # По столикам (pending)
        cursor.execute('''
            SELECT table_number, COUNT(*) as count
            FROM song_orders
            WHERE status = 'pending'
            GROUP BY table_number
            ORDER BY table_number
        ''')
        pending_by_table = cursor.fetchall()
        
        # По столикам (approved)
        cursor.execute('''
            SELECT table_number, COUNT(*) as count
            FROM song_orders
            WHERE status = 'approved'
            GROUP BY table_number
            ORDER BY table_number
        ''')
        approved_by_table = cursor.fetchall()
        
        conn.close()
        
        return {
            'pending_count': pending_count,
            'approved_count': approved_count,
            'completed_today': completed_today,
            'pending_by_table': pending_by_table,
            'approved_by_table': approved_by_table
        }

# Создаем экземпляр базы данных
db = Database()

# ============================================================================
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# ============================================================================

def is_dj(user_id: int) -> bool:
    """Проверка является ли пользователь DJ"""
    if DJ_USER_IDS and user_id in DJ_USER_IDS:
        return True
    
    db_user = db.get_user(user_id)
    return db_user and db_user['role'] == 'dj'

async def notify_djs(context: ContextTypes.DEFAULT_TYPE, message: str, order_id: int = None):
    """Отправить уведомление всем DJ"""
    dj_ids = db.get_all_djs()
    
    # Добавляем DJ из списка
    if DJ_USER_IDS:
        dj_ids.extend(DJ_USER_IDS)
    
    dj_ids = list(set(dj_ids))  # Убираем дубликаты
    
    for dj_id in dj_ids:
        try:
            if order_id:
                # Отправляем с кнопками
                keyboard = [
                    [
                        InlineKeyboardButton("✅ Одобрить", callback_data=f"approve_{order_id}"),
                        InlineKeyboardButton("❌ Отменить", callback_data=f"cancel_{order_id}")
                    ]
                ]
                reply_markup = InlineKeyboardMarkup(keyboard)
                await context.bot.send_message(
                    chat_id=dj_id,
                    text=message,
                    reply_markup=reply_markup
                )
            else:
                await context.bot.send_message(chat_id=dj_id, text=message)
        except Exception as e:
            logger.error(f"Ошибка отправки уведомления DJ {dj_id}: {e}")

async def send_next_pending_order(update: Update, context: ContextTypes.DEFAULT_TYPE, query=None):
    """Отправить следующий заказ на обработку"""
    pending = db.get_pending_orders()
    
    if not pending:
        message = "✅ Все заказы обработаны!"
        
        if query:
            await query.message.reply_text(message, reply_markup=get_dj_keyboard())
        elif update.message:
            await update.message.reply_text(message, reply_markup=get_dj_keyboard())
        elif update.callback_query:
            await update.callback_query.message.reply_text(message, reply_markup=get_dj_keyboard())
        return
    
    # Берем первый заказ
    first_order = pending[0]
    
    keyboard = [
        [
            InlineKeyboardButton("✅ Одобрить", callback_data=f"approve_{first_order['id']}"),
            InlineKeyboardButton("❌ Отменить", callback_data=f"cancel_{first_order['id']}")
        ]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    message = (
        f"Следующий заказ ({len(pending)} осталось):\n\n"
        f"ID: {first_order['id']} | Стол {first_order['table_number']}\n"
        f"🎵 {first_order['song_name']}\n"
        f"⏰ {first_order['ordered_at'][:16]}"
    )
    
    if query:
        await query.message.reply_text(message, reply_markup=reply_markup)
    elif update.message:
        await update.message.reply_text(message, reply_markup=reply_markup)
    elif update.callback_query:
        await update.callback_query.message.reply_text(message, reply_markup=reply_markup)

# ============================================================================
# ОБРАБОТЧИКИ КОМАНД И КНОПОК ДЛЯ КЛИЕНТОВ
# ============================================================================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Команда /start - начало работы с ботом"""
    user = update.effective_user
    
    # Проверка rate limit
    if not rate_limiter.check_command(user.id):
        wait_time = rate_limiter.get_wait_time_command(user.id)
        await update.message.reply_text(
            f"⏳ Слишком много запросов. Подождите {wait_time} секунд."
        )
        return ConversationHandler.END
    
    # Проверяем, является ли пользователь DJ
    if is_dj(user.id):
        db_user = db.get_user(user.id)
        if not db_user:
            db.register_user(user.id, user.username or user.first_name, 'dj')
        
        await update.message.reply_text(
            "🎧 Добро пожаловать, DJ!\n\n"
            "Используйте кнопки ниже для управления:",
            reply_markup=get_dj_keyboard()
        )
        return ConversationHandler.END
    
    # Проверяем, зарегистрирован ли клиент
    db_user = db.get_user(user.id)
    
    if db_user:
        await update.message.reply_text(
            f"👋 С возвращением!\n"
            f"Вы за столиком {db_user['table_number']}\n\n"
            f"Используйте кнопки ниже:",
            reply_markup=get_client_keyboard()
        )
        return ConversationHandler.END
    
    # Новый клиент - просим PIN
    await update.message.reply_text(
        f"🎤 Добро пожаловать в караоке!\n\n"
        f"🔐 Введите PIN-код (спросите у персонала):",
        reply_markup=ReplyKeyboardRemove()
    )
    
    return ENTERING_PIN

async def pin_entered(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Проверка PIN-кода"""
    pin = update.message.text.strip()
    user = update.effective_user
    
    if pin == CLIENT_PIN:
        # Показываем выбор столика
        keyboard = []
        row = []
        for i in range(1, TOTAL_TABLES + 1):
            row.append(f"Стол {i}")
            if i % 3 == 0:
                keyboard.append(row)
                row = []
        if row:
            keyboard.append(row)
        
        reply_markup = ReplyKeyboardMarkup(keyboard, one_time_keyboard=True)
        await update.message.reply_text(
            "✅ Добро пожаловать!\n\nВыберите ваш столик:",
            reply_markup=reply_markup
        )
        return CHOOSING_TABLE
    else:
        await update.message.reply_text(
            "❌ Неверный PIN-код. Попробуйте еще раз или /cancel"
        )
        return ENTERING_PIN

async def table_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Выбор столика"""
    text = update.message.text
    user = update.effective_user
    
    try:
        table_number = int(text.split()[-1])
        if 1 <= table_number <= TOTAL_TABLES:
            db.register_user(user.id, user.username or user.first_name, 'client', table_number)
            await update.message.reply_text(
                f"✅ Вы зарегистрированы за столиком {table_number}!\n\n"
                f"Используйте кнопки ниже:",
                reply_markup=get_client_keyboard()
            )
            return ConversationHandler.END
    except:
        pass
    
    await update.message.reply_text("❌ Неверный формат. Выберите столик из клавиатуры.")
    return CHOOSING_TABLE

async def handle_client_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка нажатий на кнопки клиента"""
    text = update.message.text
    user = update.effective_user
    
    # Проверка rate limit
    if not rate_limiter.check_command(user.id):
        wait_time = rate_limiter.get_wait_time_command(user.id)
        await update.message.reply_text(
            f"⏳ Слишком много запросов. Подождите {wait_time} секунд.",
            reply_markup=get_client_keyboard()
        )
        return ConversationHandler.END
    
    db_user = db.get_user(user.id)
    
    if not db_user or db_user['role'] != 'client':
        await update.message.reply_text(
            "❌ Сначала зарегистрируйтесь с помощью /start"
        )
        return
    
    if text == "🎵 Заказать песню":
        await update.message.reply_text(
            "🎵 Напишите название песни и исполнителя:\n"
            "Например: 'Группа крови - Кино'\n\n"
            "Или нажмите /cancel для отмены"
        )
        return ENTERING_SONG
    
    elif text == "📋 Мои песни":
        await show_my_status(update, context)
    
    elif text == "🔄 Сменить столик":
        await start_change_table(update, context)
        return CHANGING_TABLE
    
    elif text == "ℹ️ Помощь":
        await update.message.reply_text(
            "ℹ️ Помощь по боту\n\n"
            "🎵 Заказать песню - добавить песню в очередь\n"
            "📋 Мои песни - посмотреть статус ваших песен\n"
            "🔄 Сменить столик - изменить номер столика\n\n"
            "После заказа песня отправляется DJ на одобрение.\n"
            "Вы получите уведомление когда она будет добавлена в очередь.",
            reply_markup=get_client_keyboard()
        )
    
    return ConversationHandler.END

async def start_change_table(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Начать смену столика"""
    user = update.effective_user
    db_user = db.get_user(user.id)
    
    # Показываем выбор столика
    keyboard = []
    row = []
    for i in range(1, TOTAL_TABLES + 1):
        row.append(f"Стол {i}")
        if i % 3 == 0:
            keyboard.append(row)
            row = []
    if row:
        keyboard.append(row)
    
    reply_markup = ReplyKeyboardMarkup(keyboard, one_time_keyboard=True)
    await update.message.reply_text(
        f"Вы сейчас за столиком {db_user['table_number']}\n\n"
        f"Выберите новый столик:",
        reply_markup=reply_markup
    )

async def new_table_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка выбора нового столика"""
    text = update.message.text
    user = update.effective_user
    
    try:
        table_number = int(text.split()[-1])
        if 1 <= table_number <= TOTAL_TABLES:
            db.update_user_table(user.id, table_number)
            await update.message.reply_text(
                f"✅ Столик изменен на {table_number}!",
                reply_markup=get_client_keyboard()
            )
            return ConversationHandler.END
    except:
        pass
    
    await update.message.reply_text("❌ Неверный формат. Выберите столик из клавиатуры.")
    return CHANGING_TABLE

async def song_entered(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка введенной песни"""
    song_name = update.message.text.strip()
    user = update.effective_user
    db_user = db.get_user(user.id)
    
    # Проверка rate limit для заказа песен
    if not rate_limiter.check_song_order(user.id):
        wait_time = rate_limiter.get_wait_time_song(user.id)
        minutes = wait_time // 60
        seconds = wait_time % 60
        
        await update.message.reply_text(
            f"⏳ Вы заказали слишком много песен за короткий период.\n"
            f"Подождите {minutes} мин {seconds} сек перед следующим заказом.\n\n"
            f"Лимит: {RATE_LIMIT_SONG_ORDER} песен за {RATE_LIMIT_PERIOD // 60} минут",
            reply_markup=get_client_keyboard()
        )
        return ConversationHandler.END
    
    if len(song_name) < 3:
        await update.message.reply_text(
            "❌ Название слишком короткое. Попробуйте еще раз:"
        )
        return ENTERING_SONG
    
    # Добавляем песню в заказы (pending)
    order_id = db.add_song_order(db_user['user_id'], db_user['table_number'], song_name)
    
    await update.message.reply_text(
        f"✅ Заказ отправлен!\n\n"
        f"🎵 {song_name}\n"
        f"🪑 Столик: {db_user['table_number']}\n\n"
        f"⏳ Ожидает одобрения DJ\n"
        f"Вы получите уведомление когда песня будет добавлена в очередь.",
        reply_markup=get_client_keyboard()
    )
    
    # Уведомляем всех DJ о новом заказе
    notification = (
        f"🆕 Новый заказ!\n\n"
        f"ID: {order_id} | Стол {db_user['table_number']}\n"
        f"🎵 {song_name}"
    )
    await notify_djs(context, notification, order_id)
    
    return ConversationHandler.END

async def show_my_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Показать статус песен пользователя"""
    user = update.effective_user
    db_user = db.get_user(user.id)
    
    if not db_user or db_user['role'] != 'client':
        await update.message.reply_text("❌ Команда только для клиентов")
        return
    
    # Получаем ожидающие одобрения
    pending_songs = db.get_user_pending_songs(user.id)
    
    # Получаем песни в очереди
    queue_songs = db.get_user_queue_songs(user.id)
    
    # Общее количество песен в очереди
    total_queue = len(db.get_queue())
    
    if not pending_songs and not queue_songs:
        await update.message.reply_text(
            f"📭 У вас нет песен\n\n"
            f"Нажмите '🎵 Заказать песню' чтобы добавить",
            reply_markup=get_client_keyboard()
        )
        return
    
    message = f"🎵 Ваши песни (стол {db_user['table_number']}):\n\n"
    
    if pending_songs:
        message += "⏳ Ожидают одобрения DJ:\n"
        for song in pending_songs:
            message += f"   • {song['song_name']}\n"
        message += "\n"
    
    if queue_songs:
        message += "✅ В очереди на исполнение:\n"
        for song in queue_songs:
            message += f"   {song['position']}. {song['song_name']}\n"
        message += f"\n📊 Всего песен в очереди: {total_queue}\n"
    
    await update.message.reply_text(message, reply_markup=get_client_keyboard())

# ============================================================================
# ОБРАБОТЧИКИ КОМАНД И КНОПОК ДЛЯ DJ
# ============================================================================

async def handle_dj_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка нажатий на кнопки DJ"""
    text = update.message.text
    user = update.effective_user
    
    # Проверка rate limit
    if not rate_limiter.check_command(user.id):
        wait_time = rate_limiter.get_wait_time_command(user.id)
        await update.message.reply_text(
            f"⏳ Слишком много запросов. Подождите {wait_time} секунд.",
            reply_markup=get_dj_keyboard()
        )
        return
    
    if not is_dj(user.id):
        await update.message.reply_text("❌ Только для DJ")
        return
    
    if text == "⏳ Новые заказы":
        await show_pending(update, context)
    
    elif text == "📋 Очередь":
        await show_queue_dj(update, context)
    
    elif text == "📊 Статистика":
        await show_stats(update, context)
    
    elif text == "ℹ️ Помощь":
        await update.message.reply_text(
            "ℹ️ Помощь DJ\n\n"
            "⏳ Новые заказы - просмотр и обработка заказов\n"
            "📋 Очередь - список песен в очереди\n"
            "📊 Статистика - статистика по столикам\n\n"
            "После обработки заказа автоматически показывается следующий.\n"
            "Вы получаете уведомления о новых заказах автоматически.",
            reply_markup=get_dj_keyboard()
        )

async def show_pending(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Показать ожидающие одобрения заказы"""
    user = update.effective_user
    
    if not is_dj(user.id):
        await update.message.reply_text("❌ Только для DJ")
        return
    
    try:
        pending = db.get_pending_orders()
        
        if not pending:
            await update.message.reply_text(
                "📋 Нет заказов на одобрение",
                reply_markup=get_dj_keyboard()
            )
            return
        
        message = f"⏳ Заказов на одобрение: {len(pending)}\n\n"
        
        for order in pending[:5]:  # Показываем первые 5
            message += (
                f"ID: {order['id']} | Стол {order['table_number']}\n"
                f"🎵 {order['song_name']}\n"
                f"⏰ {order['ordered_at'][:16]}\n\n"
            )
        
        if len(pending) > 5:
            message += f"... и еще {len(pending) - 5} заказов"
        
        await update.message.reply_text(message, reply_markup=get_dj_keyboard())
        
        # Отправляем первый заказ с кнопками
        await send_next_pending_order(update, context)
        
    except Exception as e:
        logger.error(f"Ошибка в show_pending: {e}")
        await update.message.reply_text(
            f"❌ Произошла ошибка: {str(e)}",
            reply_markup=get_dj_keyboard()
        )

async def show_queue_dj(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Показать очередь для DJ с кнопкой для отметки исполнения"""
    user = update.effective_user
    
    if not is_dj(user.id):
        await update.message.reply_text("❌ Только для DJ")
        return
    
    queue = db.get_queue()
    
    if not queue:
        await update.message.reply_text(
            "📋 Очередь пуста",
            reply_markup=get_dj_keyboard()
        )
        return
    
    message = "📋 Очередь песен:\n\n"
    
    for index, song in enumerate(queue[:15], 1):
        marker = "▶️" if index == 1 else f"{index}."
        message += f"{marker} ID:{song['id']} | Стол {song['table_number']}: {song['song_name']}\n"
    
    if len(queue) > 15:
        message += f"\n... и еще {len(queue) - 15} песен(и)"
    
    message += f"\n\nВсего в очереди: {len(queue)} песен(и)"
    
    # Добавляем кнопку для отметки первой песни как исполненной
    keyboard = [[InlineKeyboardButton("✅ Песня исполнена", callback_data="complete_first")]]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    await update.message.reply_text(message, reply_markup=reply_markup)

async def show_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Показать статистику"""
    user = update.effective_user
    
    if not is_dj(user.id):
        await update.message.reply_text("❌ Только для DJ")
        return
    
    stats = db.get_stats()
    
    message = "📊 Статистика:\n\n"
    message += f"⏳ Ожидают одобрения: {stats['pending_count']}\n"
    message += f"✅ В очереди: {stats['approved_count']}\n"
    message += f"✔️ Исполнено сегодня: {stats['completed_today']}\n\n"
    
    if stats['pending_by_table']:
        message += "⏳ Ожидают одобрения по столикам:\n"
        for table, count in stats['pending_by_table']:
            message += f"   Стол {table}: {count} песен(и)\n"
        message += "\n"
    
    if stats['approved_by_table']:
        message += "✅ В очереди по столикам:\n"
        for table, count in stats['approved_by_table']:
            message += f"   Стол {table}: {count} песен(и)\n"
    
    if not stats['pending_by_table'] and not stats['approved_by_table']:
        message += "Нет активных заказов"
    
    await update.message.reply_text(message, reply_markup=get_dj_keyboard())

async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка нажатий на inline кнопки"""
    query = update.callback_query
    await query.answer()
    
    user = update.effective_user
    
    if not is_dj(user.id):
        await query.edit_message_text("❌ Только для DJ")
        return
    
    data = query.data
    
    try:
        if data == "complete_first":
            # Отмечаем первую песню в очереди как исполненную
            queue = db.get_queue()
            
            if not queue:
                await query.edit_message_text("📋 Очередь пуста")
                return
            
            first_song = queue[0]
            db.update_song_status(first_song['id'], 'completed')
            
            await query.edit_message_text(
                f"✅ Песня отмечена как исполненная\n"
                f"🎵 {first_song['song_name']}\n"
                f"🪑 Стол {first_song['table_number']}"
            )
            
            # Показываем обновленную очередь
            await show_queue_dj(update, context)
            
        elif data.startswith("approve_"):
            order_id = int(data.split("_")[1])
            song = db.get_song_order(order_id)
            
            if not song:
                await query.edit_message_text("❌ Заказ не найден")
                return
            
            if song['status'] != 'pending':
                await query.edit_message_text("❌ Заказ уже обработан")
                # Показываем следующий
                pending = db.get_pending_orders()
                
                if pending:
                    first_order = pending[0]
                    keyboard = [
                        [
                            InlineKeyboardButton("✅ Одобрить", callback_data=f"approve_{first_order['id']}"),
                            InlineKeyboardButton("❌ Отменить", callback_data=f"cancel_{first_order['id']}")
                        ]
                    ]
                    reply_markup = InlineKeyboardMarkup(keyboard)
                    
                    message = (
                        f"Следующий заказ ({len(pending)} осталось):\n\n"
                        f"ID: {first_order['id']} | Стол {first_order['table_number']}\n"
                        f"🎵 {first_order['song_name']}\n"
                        f"⏰ {first_order['ordered_at'][:16]}"
                    )
                    
                    await query.message.reply_text(message, reply_markup=reply_markup)
                return
            
            # Одобряем песню
            db.update_song_status(order_id, 'approved')
            
            # Уведомляем пользователя
            try:
                queue_songs = db.get_user_queue_songs(song['user_id'])
                position = next((s['position'] for s in queue_songs if s['id'] == order_id), 0)
                
                await context.bot.send_message(
                    chat_id=song['user_id'],
                    text=f"✅ Ваша песня добавлена в очередь!\n"
                         f"🎵 {song['song_name']}\n"
                         f"📍 Позиция в очереди: {position}"
                )
            except Exception as e:
                logger.error(f"Ошибка отправки уведомления: {e}")
            
            # Показываем подтверждение и следующий заказ
            await query.edit_message_text(
                f"✅ Песня одобрена и добавлена в очередь\n"
                f"🎵 {song['song_name']}\n"
                f"🪑 Стол {song['table_number']}"
            )
            
            # Автоматически показываем следующий заказ
            pending = db.get_pending_orders()
            
            if pending:
                first_order = pending[0]
                keyboard = [
                    [
                        InlineKeyboardButton("✅ Одобрить", callback_data=f"approve_{first_order['id']}"),
                        InlineKeyboardButton("❌ Отменить", callback_data=f"cancel_{first_order['id']}")
                    ]
                ]
                reply_markup = InlineKeyboardMarkup(keyboard)
                
                message = (
                    f"Следующий заказ ({len(pending)} осталось):\n\n"
                    f"ID: {first_order['id']} | Стол {first_order['table_number']}\n"
                    f"🎵 {first_order['song_name']}\n"
                    f"⏰ {first_order['ordered_at'][:16]}"
                )
                
                await query.message.reply_text(message, reply_markup=reply_markup)
            else:
                await query.message.reply_text("✅ Все заказы обработаны!", reply_markup=get_dj_keyboard())
            
        elif data.startswith("cancel_"):
            order_id = int(data.split("_")[1])
            song = db.get_song_order(order_id)
            
            if not song:
                await query.edit_message_text("❌ Заказ не найден")
                return
            
            if song['status'] != 'pending':
                await query.edit_message_text("❌ Заказ уже обработан")
                # Показываем следующий
                pending = db.get_pending_orders()
                
                if pending:
                    first_order = pending[0]
                    keyboard = [
                        [
                            InlineKeyboardButton("✅ Одобрить", callback_data=f"approve_{first_order['id']}"),
                            InlineKeyboardButton("❌ Отменить", callback_data=f"cancel_{first_order['id']}")
                        ]
                    ]
                    reply_markup = InlineKeyboardMarkup(keyboard)
                    
                    message = (
                        f"Следующий заказ ({len(pending)} осталось):\n\n"
                        f"ID: {first_order['id']} | Стол {first_order['table_number']}\n"
                        f"🎵 {first_order['song_name']}\n"
                        f"⏰ {first_order['ordered_at'][:16]}"
                    )
                    
                    await query.message.reply_text(message, reply_markup=reply_markup)
                return
            
            # Показываем кнопки с причинами отмены
            keyboard = []
            for reason in CANCEL_REASONS:
                keyboard.append([InlineKeyboardButton(reason, callback_data=f"reason_{order_id}_{CANCEL_REASONS.index(reason)}")])
            
            reply_markup = InlineKeyboardMarkup(keyboard)
            
            await query.edit_message_text(
                f"Выберите причину отмены:\n\n"
                f"🎵 {song['song_name']}\n"
                f"🪑 Стол {song['table_number']}",
                reply_markup=reply_markup
            )
            
        elif data.startswith("reason_"):
            parts = data.split("_")
            order_id = int(parts[1])
            reason_index = int(parts[2])
            reason = CANCEL_REASONS[reason_index]
            
            song = db.get_song_order(order_id)
            
            if not song:
                await query.edit_message_text("❌ Заказ не найден")
                return
            
            if song['status'] != 'pending':
                await query.edit_message_text("❌ Заказ уже обработан")
                # Показываем следующий
                pending = db.get_pending_orders()
                
                if pending:
                    first_order = pending[0]
                    keyboard = [
                        [
                            InlineKeyboardButton("✅ Одобрить", callback_data=f"approve_{first_order['id']}"),
                            InlineKeyboardButton("❌ Отменить", callback_data=f"cancel_{first_order['id']}")
                        ]
                    ]
                    reply_markup = InlineKeyboardMarkup(keyboard)
                    
                    message = (
                        f"Следующий заказ ({len(pending)} осталось):\n\n"
                        f"ID: {first_order['id']} | Стол {first_order['table_number']}\n"
                        f"🎵 {first_order['song_name']}\n"
                        f"⏰ {first_order['ordered_at'][:16]}"
                    )
                    
                    await query.message.reply_text(message, reply_markup=reply_markup)
                return
            
            # Отменяем песню
            db.update_song_status(order_id, 'cancelled', reason)
            
            # Уведомляем пользователя
            try:
                await context.bot.send_message(
                    chat_id=song['user_id'],
                    text=f"❌ Ваша песня отменена\n"
                         f"🎵 {song['song_name']}\n"
                         f"Причина: {reason}"
                )
            except Exception as e:
                logger.error(f"Ошибка отправки уведомления: {e}")
            
            # Показываем подтверждение и следующий заказ
            await query.edit_message_text(
                f"✅ Песня отменена\n"
                f"🎵 {song['song_name']}\n"
                f"🪑 Стол {song['table_number']}\n"
                f"Причина: {reason}"
            )
            
            # Автоматически показываем следующий заказ
            pending = db.get_pending_orders()
            
            if pending:
                first_order = pending[0]
                keyboard = [
                    [
                        InlineKeyboardButton("✅ Одобрить", callback_data=f"approve_{first_order['id']}"),
                        InlineKeyboardButton("❌ Отменить", callback_data=f"cancel_{first_order['id']}")
                    ]
                ]
                reply_markup = InlineKeyboardMarkup(keyboard)
                
                message = (
                    f"Следующий заказ ({len(pending)} осталось):\n\n"
                    f"ID: {first_order['id']} | Стол {first_order['table_number']}\n"
                    f"🎵 {first_order['song_name']}\n"
                    f"⏰ {first_order['ordered_at'][:16]}"
                )
                
                await query.message.reply_text(message, reply_markup=reply_markup)
            else:
                await query.message.reply_text("✅ Все заказы обработаны!", reply_markup=get_dj_keyboard())
    
    except Exception as e:
        logger.error(f"Ошибка в button_callback: {e}")
        await query.edit_message_text(f"❌ Произошла ошибка: {str(e)}")

async def become_dj(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Команда /becomeadj - стать DJ (с паролем)"""
    user = update.effective_user
    
    if is_dj(user.id):
        await update.message.reply_text(
            "✅ Вы уже DJ",
            reply_markup=get_dj_keyboard()
        )
        return
    
    if not context.args:
        await update.message.reply_text(
            "🔐 Использование: /becomeadj [пароль]\n"
            "Пример: /becomeadj dj2024"
        )
        return
    
    password = " ".join(context.args)
    
    if password == DJ_PASSWORD:
        db.register_user(user.id, user.username or user.first_name, 'dj')
        await update.message.reply_text(
            "✅ Вы авторизованы как DJ!\n\n"
            "Используйте кнопки ниже для управления:",
            reply_markup=get_dj_keyboard()
        )
    else:
        await update.message.reply_text("❌ Неверный пароль")

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Отмена текущего действия"""
    user = update.effective_user
    db_user = db.get_user(user.id)
    
    if db_user:
        if db_user['role'] == 'dj':
            keyboard = get_dj_keyboard()
        else:
            keyboard = get_client_keyboard()
    else:
        keyboard = ReplyKeyboardRemove()
    
    await update.message.reply_text(
        "❌ Действие отменено",
        reply_markup=keyboard
    )
    return ConversationHandler.END

async def unknown_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка неопознанных команд и сообщений"""
    user = update.effective_user
    db_user = db.get_user(user.id)
    
    if db_user:
        if db_user['role'] == 'dj':
            keyboard = get_dj_keyboard()
            message = "❌ Команда не распознана\n\nИспользуйте кнопки меню для навигации"
        else:
            keyboard = get_client_keyboard()
            message = "❌ Команда не распознана\n\nИспользуйте кнопки меню для навигации"
    else:
        keyboard = ReplyKeyboardRemove()
        message = "❌ Команда не распознана\n\nИспользуйте /start для начала работы"
    
    await update.message.reply_text(message, reply_markup=keyboard)

# ============================================================================
# ОБРАБОТЧИКИ ОШИБОК
# ============================================================================

async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    """Глобальный обработчик ошибок"""
    logger.error(f"Exception while handling an update: {context.error}")
    
    try:
        if isinstance(update, Update) and update.effective_message:
            user = update.effective_user
            db_user = db.get_user(user.id) if user else None
            
            if db_user and db_user['role'] == 'dj':
                keyboard = get_dj_keyboard()
            elif db_user:
                keyboard = get_client_keyboard()
            else:
                keyboard = ReplyKeyboardRemove()
            
            await update.effective_message.reply_text(
                "❌ Произошла ошибка. Попробуйте еще раз или обратитесь к администратору.",
                reply_markup=keyboard
            )
    except Exception as e:
        logger.error(f"Ошибка при отправке сообщения об ошибке: {e}")

# ============================================================================
# ГЛАВНАЯ ФУНКЦИЯ
# ============================================================================

def main():
    """Запуск бота"""
    
    # Проверяем токен
    if BOT_TOKEN == "ВАШ_ТОКЕН_ОТ_BOTFATHER":
        print("❌ ОШИБКА: Необходимо указать токен бота!")
        print("Получите токен у @BotFather и замените в коде BOT_TOKEN")
        return
    
    print("🔧 Инициализация бота...")
    print(f"📊 Количество столиков: {TOTAL_TABLES}")
    print(f"🔐 PIN-код для клиентов: {CLIENT_PIN}")
    print(f"👥 DJ ID в списке: {DJ_USER_IDS if DJ_USER_IDS else 'не указаны'}")
    print(f"⏱️  Rate limiting: {RATE_LIMIT_SONG_ORDER} песен/{RATE_LIMIT_PERIOD}сек, {RATE_LIMIT_COMMANDS} команд/{RATE_LIMIT_COMMAND_PERIOD}сек")
    
    # Создаем приложение
    try:
        application = Application.builder().token(BOT_TOKEN).build()
        print("✅ Приложение создано")
    except Exception as e:
        print(f"❌ Ошибка создания приложения: {e}")
        return
    
    # Конверсейшен хендлер для регистрации клиента
    registration_handler = ConversationHandler(
        entry_points=[CommandHandler('start', start)],
        states={
            ENTERING_PIN: [MessageHandler(filters.TEXT & ~filters.COMMAND, pin_entered)],
            CHOOSING_TABLE: [MessageHandler(filters.TEXT & ~filters.COMMAND, table_chosen)],
        },
        fallbacks=[CommandHandler('cancel', cancel)],
    )
    
    # Конверсейшен хендлер для заказа песни
    order_handler = ConversationHandler(
        entry_points=[
            MessageHandler(filters.Regex("^🎵 Заказать песню$"), handle_client_button)
        ],
        states={
            ENTERING_SONG: [MessageHandler(filters.TEXT & ~filters.COMMAND, song_entered)],
        },
        fallbacks=[CommandHandler('cancel', cancel)],
    )
    
    # Конверсейшен хендлер для смены столика
    change_table_handler = ConversationHandler(
        entry_points=[
            MessageHandler(filters.Regex("^🔄 Сменить столик$"), handle_client_button)
        ],
        states={
            CHANGING_TABLE: [MessageHandler(filters.TEXT & ~filters.COMMAND, new_table_chosen)],
        },
        fallbacks=[CommandHandler('cancel', cancel)],
    )
    
    # Добавляем обработчики
    print("📝 Регистрация обработчиков...")
    application.add_handler(registration_handler)
    application.add_handler(order_handler)
    application.add_handler(change_table_handler)
    
    # Обработчики кнопок
    application.add_handler(MessageHandler(
        filters.Regex("^(📋 Мои песни|ℹ️ Помощь)$"), 
        handle_client_button
    ))
    application.add_handler(MessageHandler(
        filters.Regex("^(⏳ Новые заказы|📋 Очередь|📊 Статистика)$"), 
        handle_dj_button
    ))
    
    # Команды DJ
    application.add_handler(CommandHandler('becomeadj', become_dj))
    
    # Обработчик callback кнопок
    application.add_handler(CallbackQueryHandler(button_callback))
    
    # Обработчик неопознанных команд (должен быть последним!)
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, unknown_command))
    application.add_handler(MessageHandler(filters.COMMAND, unknown_command))
    
    print("✅ Все обработчики зарегистрированы")
    
    # Добавляем глобальный обработчик ошибок
    application.add_error_handler(error_handler)
    print("✅ Обработчик ошибок установлен")
    
    # Запускаем бота
    print("=" * 50)
    print("🤖 БОТ УСПЕШНО ЗАПУЩЕН!")
    print("=" * 50)
    print("📱 Найдите вашего бота в Telegram")
    print("⚡ Нажмите Ctrl+C для остановки")
    print("=" * 50)
    
    try:
        application.run_polling(allowed_updates=Update.ALL_TYPES)
    except KeyboardInterrupt:
        print("\n👋 Бот остановлен")
    except Exception as e:
        print(f"\n❌ Критическая ошибка: {e}")
        logger.error(f"Критическая ошибка при запуске: {e}")

if __name__ == '__main__':
    main()