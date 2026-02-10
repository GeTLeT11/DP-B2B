import telebot
from telebot import types
import requests
from decimal import Decimal, InvalidOperation
import re

api_token = '7787375940:AAFtlQlY7nOwO6ZlT7C6JJbPOcz-erPkN98'
bot = telebot.TeleBot(api_token)

# статусы заказов uuid - название
STATUS_MAP = {
    "f6ab87a4-89b2-4218-b5ba-862373309087": "Ожидает оплаты",
    "dac20e59-8ae7-472a-8d0b-23d89c63ee96": "Размещение",
    "df465569-59dd-4e58-85b2-262453c79de3": "Ошибка"
}

def parse_price_to_decimal(price_raw):
    """
    Безопасно парсим цену в Decimal.
    """
    if price_raw is None:
        return Decimal('0')
    s = str(price_raw)
    s = re.sub(r'[^\d\.,\-]', '', s)
    s = s.replace(',', '.')
    if s in ('', '.', '-', '-.', '-,'):
        return Decimal('0')
    try:
        return Decimal(s)
    except InvalidOperation:
        s2 = re.sub(r'[^0-9\.\-]', '', s)
        try:
            return Decimal(s2) if s2 else Decimal('0')
        except InvalidOperation:
            return Decimal('0')

# храним текущую страницу заказов для пользователя
user_order_page = {}
per_page = 5
# временное состояние пользователя на этапе авторизации
user_state = {}
# сохраняем токен после прохождения авторизации
user_token = {}

# сохраняем ФИО и id пользователя после логина
user_fio = {}
user_id = {}
# временное состояние для операций (добавление комментария / создание нового обращения)
user_comment_state = {}

# ---------------- ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ----------------

def _fetch_json(url, headers=None, timeout=6):
    """Вспомогательная: запрос -> json (без краша)."""
    try:
        r = requests.get(url, headers=headers or {}, timeout=timeout)
        if r.status_code == 200:
            return r.json()
    except requests.RequestException:
        pass
    return None

def format_user_name(user_obj: dict, fallback_id=None):
    """Собираем ФИО из user объекта (surname, name, secondname)."""
    if not user_obj or not isinstance(user_obj, dict):
        return f"ID {fallback_id}" if fallback_id else "Неизвестный"
    fio = " ".join(filter(None, [
        user_obj.get("surname"),
        user_obj.get("name"),
        user_obj.get("secondname")
    ]))
    return fio.strip() if fio.strip() else (f"ID {fallback_id}" if fallback_id else "Неизвестный")

def get_ticket_statuses_map(token):
    headers = {"Authorization": f"Bearer {token}"}
    url = 'https://b2b.devfedtex.ru/api/v1/statuses?filter=[["model_name","=","Ticket"]]'
    j = _fetch_json(url, headers=headers)
    if j:
        items = j.get("data", {}).get("data", [])
        return {it.get("id"): it.get("name") for it in items if it.get("id")}
    return {}

def get_ticket_type(type_id, token):
    if not type_id:
        return "—"
    headers = {"Authorization": f"Bearer {token}"}
    url1 = f"https://b2b.devfedtex.ru/api/v1/admin/types/{type_id}"
    j = _fetch_json(url1, headers=headers)
    if j and isinstance(j.get("data"), dict):
        return j["data"].get("name") or "—"
    url2 = f"https://b2b.devfedtex.ru/api/v1/types/{type_id}"
    j = _fetch_json(url2, headers=headers)
    if j and isinstance(j.get("data"), dict):
        return j["data"].get("name") or "—"
    return "Неизвестный тип"

def get_user_name(uid, token):
    """
    Попытка получить ФИО клиента по user_id через API.
    Возвращает строку (ФИО) или uid.
    """
    if not uid:
        return "—"
    headers = {"Authorization": f"Bearer {token}"}
    # try admin/users
    url1 = f"https://b2b.devfedtex.ru/api/v1/admin/users?filter=[[\"id\",\"=\",\"{uid}\"]]"
    j = _fetch_json(url1, headers=headers)
    if j:
        arr = j.get("data", {}).get("data", [])
        if arr:
            u = arr[0]
            fio = " ".join(filter(None, [u.get("surname"), u.get("name"), u.get("secondname")]))
            return fio or uid
    # fallback users
    url2 = f"https://b2b.devfedtex.ru/api/v1/users?filter=[[\"id\",\"=\",\"{uid}\"]]"
    j = _fetch_json(url2, headers=headers)
    if j:
        arr = j.get("data", {}).get("data", [])
        if arr:
            u = arr[0]
            fio = " ".join(filter(None, [u.get("surname"), u.get("name"), u.get("secondname")]))
            return fio or uid
    return uid

def get_ticket_detail_by_id(ticket_id, token):
    headers = {"Authorization": f"Bearer {token}"}
    url_main = f"https://b2b.devfedtex.ru/api/v1/tickets/{ticket_id}"
    j = _fetch_json(url_main, headers=headers)
    if j and j.get("data"):
        return j.get("data")
    url_admin = f"https://b2b.devfedtex.ru/api/v1/admin/tickets/{ticket_id}"
    j2 = _fetch_json(url_admin, headers=headers)
    if j2 and j2.get("data"):
        return j2.get("data")
    return None

def try_fetch_current_user(token, login_hint=None):
    """
    Попытка получить текущего пользователя (id и ФИО) по токену.
    Пытаем несколько распространённых endpoint'ов и поиск по email как fallback.
    Возвращает (uid, fio) или (None, None).
    """
    headers = {"Authorization": f"Bearer {token}"}
    candidates = [
        "https://b2b.devfedtex.ru/api/v1/profile",
        "https://b2b.devfedtex.ru/api/v1/users/me",
        "https://b2b.devfedtex.ru/api/v1/auth/me",
    ]
    for url in candidates:
        j = _fetch_json(url, headers=headers)
        if j:
            data = j.get("data") if isinstance(j, dict) else j
            if isinstance(data, dict) and data.get("id"):
                uid = data.get("id")
                fio = " ".join(filter(None, [data.get("surname"), data.get("name"), data.get("secondname")]))
                fio = fio or data.get("fio") or data.get("name") or ""
                return uid, fio
    # fallback: по email (login_hint) - если передан
    if login_hint:
        url = f"https://b2b.devfedtex.ru/api/v1/users?filter=[[\"email\",\"=\",\"{login_hint}\"]]"
        j = _fetch_json(url, headers=headers)
        if j:
            arr = j.get("data", {}).get("data", [])
            if arr:
                u = arr[0]
                uid = u.get("id")
                fio = " ".join(filter(None, [u.get("surname"), u.get("name"), u.get("secondname")]))
                return uid, fio
    return None, None

# ---------------- КЛАВИАТУРЫ ----------------

def main_user_menu(is_admin=False):
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    markup.add(types.KeyboardButton("Обращения"), types.KeyboardButton("Заказы"))
    if is_admin:
        markup.add(types.KeyboardButton("Администрирование"))
    markup.add(types.KeyboardButton("Выход"))
    return markup


def main_user_menu1(chat_id):
    """Отображает главное меню для пользователя, с учётом его роли."""
    is_admin = user_state.get(chat_id, {}).get("is_admin", False)
    kb = main_user_menu(is_admin)
    bot.send_message(chat_id, "🏠 Главное меню:", reply_markup=kb)

def auth_menu():
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    markup.add(types.KeyboardButton("Войти"))
    return markup

# ---------------- AUTH ----------------

@bot.message_handler(commands=['start'])
def start(message):
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    markup.add(types.KeyboardButton("Войти"))
    save_chat_id(message.chat.id)
    bot.send_message(message.chat.id, "Добро пожаловать к b2b.fedtex - бот! Нажмите 'Войти', чтобы перейти в личный кабинет b2b.fedtex.", reply_markup=markup)

@bot.message_handler(func=lambda message: message.text == "Войти")
def login_start(message):
    user_state[message.chat.id] = {'step': 'waiting_login'}
    bot.send_message(message.chat.id, "Введите логин:")

@bot.message_handler(func=lambda message: user_state.get(message.chat.id, {}).get('step') == 'waiting_login')
def get_login(message):
    user_state[message.chat.id]['login'] = message.text
    user_state[message.chat.id]['step'] = 'waiting_password'
    bot.send_message(message.chat.id, "Введите пароль:")

@bot.message_handler(func=lambda message: user_state.get(message.chat.id, {}).get('step') == 'waiting_password')
def get_password(message):
    chat_id = message.chat.id
    login = user_state.get(chat_id, {}).get('login')
    password = message.text

    try:
        response = requests.post(
            "https://b2b.devfedtex.ru/api/v1/auth/login",
            json={"email": login, "password": password},
            timeout=5
        )

        # очищаем step, но сохраняем общий state
        if chat_id in user_state:
            user_state[chat_id].pop('step', None)

        if response.status_code == 200:
            resp_json = response.json()
            token = resp_json.get('data') or resp_json.get('token') or resp_json.get('access_token')
            if token:
                user_token[chat_id] = token

                # проверка роли пользователя
                is_admin = False
                try:
                    headers = {"Authorization": f"Bearer {token}"}
                    resp_me = requests.get("https://b2b.devfedtex.ru/api/v1/user/me", headers=headers, timeout=5)
                    if resp_me.status_code == 200:
                        data_me = resp_me.json()
                        role = data_me.get("role") or (data_me.get("data", {}) if isinstance(data_me.get("data"), dict) else {}).get("role")
                        if role == "admin":
                            is_admin = True
                except requests.RequestException:
                    pass

                # не затираем полностью состояние
                user_state.setdefault(chat_id, {})
                user_state[chat_id].update({"is_admin": is_admin, "menu": "main"})

                bot.send_message(
                    chat_id,
                    "✅ Вы успешно вошли!",
                    reply_markup=main_user_menu(is_admin)
                )
            else:
                bot.send_message(chat_id, "Ошибка авторизации: токен не получен.")
        else:
            bot.send_message(chat_id, "Неверный логин или пароль. Попробуйте снова /start.")
    except requests.RequestException:
        bot.send_message(chat_id, "Ошибка соединения с сервером. Попробуйте позже.")

@bot.message_handler(func=lambda message: message.text == "Выход")
def logout(message):
    chat = message.chat.id
    
    try:
        user_token.pop(chat, None)
        user_id.pop(chat, None)
        user_state.pop(chat, None)
        user_fio.pop(chat, None)
        bot.send_message(chat, "Вы успешно вышли.", reply_markup=auth_menu())
    except Exception:
        bot.send_message(chat, "Ошибка при выходе. Попробуйте позже.")
        
# 🔹 обработчик кнопки "Администрирование"
@bot.message_handler(func=lambda message: message.text == "Администрирование")
def admin_panel(message):
    chat_id = message.chat.id

    # проверка прав
    if not user_state.get(chat_id, {}).get("is_admin"):
        bot.send_message(chat_id, "❌ У вас нет прав администратора.")
        return

    # сохраняем состояние меню
    user_state[chat_id]["menu"] = "admin"

    # создаём клавиатуру админки
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    markup.add(types.KeyboardButton("Рассылка"))
    markup.add(types.KeyboardButton("⬅ Вернуться в главное меню"))

    bot.send_message(
        chat_id,
        "👑 Добро пожаловать в панель администратора!\nВыберите действие:",
        reply_markup=markup
    )

# 🔹 возврат из панели администратора (уникальный)
@bot.message_handler(func=lambda message: message.text == "⬅ Вернуться в главное меню")
def go_back_from_admin(message):
    chat_id = message.chat.id

    # проверяем, действительно ли пользователь был в админке
    if user_state.get(chat_id, {}).get("menu") != "admin":
        return  # не перехватываем другие "Вернуться"

    # очищаем текущее состояние
    user_state[chat_id]["menu"] = "main"

    # возвращаем обычное меню
    is_admin = user_state.get(chat_id, {}).get("is_admin", False)
    bot.send_message(
        chat_id,
        "🏠 Возврат в главное меню.",
        reply_markup=main_user_menu(is_admin)
    )

# ---------------- ЗАКАЗЫ (не трогаем логику) ----------------

@bot.message_handler(func=lambda message: message.text == "Заказы")
def orders(message, page: int = 1):
    chat_id = message.chat.id
    token = user_token.get(chat_id)

    if not token:
        bot.send_message(chat_id, "❗ Вы не авторизованы. Пожалуйста, войдите в систему.")
        return

    try:
        headers = {"Authorization": f"Bearer {token}"}
        response = requests.get(
            f"https://b2b.devfedtex.ru/api/v1/orders"
            f"?filter=[]&sort=[[\"created_at\",\"desc\"]]&page={page}&perpage={per_page}",
            headers=headers,
            timeout=5
        )

        if response.status_code != 200:
            bot.send_message(chat_id, "❌ Не удалось получить список заказов. Попробуйте позже.")
            return

        orders_data = response.json().get("data", {}).get("data", [])
        if not orders_data:
            bot.send_message(chat_id, "📭 У вас пока нет заказов.")
            return

        user_state.setdefault(chat_id, {})
        user_state[chat_id].update({"page": page, "orders": orders_data})

        keyboard = types.ReplyKeyboardMarkup(resize_keyboard=True)
        keyboard.add("Вернуться")
        for order in orders_data:
            number = order.get("number", "—")
            keyboard.add(f"Заказ: {number}")

        nav_buttons = []
        if page > 1:
            nav_buttons.append("⬅ Назад")
        if len(orders_data) == per_page:
            nav_buttons.append("Вперед ➡")
        if nav_buttons:
            keyboard.add(*nav_buttons)

        bot.send_message(chat_id, f"📃 Страница {page} заказов:", reply_markup=keyboard)

    except requests.RequestException:
        bot.send_message(chat_id, "⚠ Ошибка соединения с сервером. Повторите позже.")


@bot.message_handler(func=lambda message: message.text in ["⬅ Назад", "Вперед ➡"] or message.text.startswith("Заказ: "))
def orders_navigation(message):
    chat_id = message.chat.id
    state = user_state.get(chat_id, {"page": 1})
    current_page = state.get("page", 1)
    if message.text == "⬅ Назад":
        orders(message, page=current_page - 1)
    elif message.text == "Вперед ➡":
        orders(message, page=current_page + 1)
    elif message.text.startswith("Заказ: "):
        number = message.text.replace("Заказ: ", "").strip()
        orders_data = state.get("orders", [])
        order = next((o for o in orders_data if o.get("number") == number), None)
        if not order:
            bot.send_message(chat_id, "⚠ Не удалось найти заказ.")
            return

        order_id = order.get("id")
        place_id = order.get("place_id")
        status_id = order.get("status_id")

        state["selected_order"] = {"id": order_id, "place_id": place_id, "number": number, "status_id": status_id}
        user_state.setdefault(chat_id, {}).update(state)

        kb = types.InlineKeyboardMarkup()
        kb.add(types.InlineKeyboardButton("📌 Получатель", callback_data=f"person:{chat_id}"))
        kb.add(types.InlineKeyboardButton("🛒 Товары", callback_data=f"products:{chat_id}"))
        kb.add(types.InlineKeyboardButton("⬅ Назад к заказам", callback_data=f"back:{chat_id}"))

        bot.send_message(chat_id, f"📦 Заказ № {number}\nВыберите действие:", reply_markup=kb)

@bot.callback_query_handler(func=lambda call: call.data.startswith(("person:", "products:", "back:")))
def order_inline_handler(call):
    token = user_token.get(call.message.chat.id)
    headers = {"Authorization": f"Bearer {token}"}

    parts = call.data.split(":")
    action, chat_id = parts[0], int(parts[1])

    state = user_state.get(chat_id, {})
    selected = state.get("selected_order", {})
    order_id = selected.get("id")
    place_id = selected.get("place_id")
    number = selected.get("number")

    if not order_id or not place_id:
        bot.send_message(chat_id, "⚠ Данные заказа не найдены.")
        return

    if action == "person":
        try:
            resp = requests.get(
                f"https://b2b.devfedtex.ru/api/v1/places/{place_id}/persons",
                headers=headers,
                timeout=5
            )
            if resp.status_code == 200:
                persons = resp.json().get("data", {}).get("data", [])
                if persons:
                    p = persons[0]
                    fn = p.get("first_name", "")
                    mn = p.get("middle_name", "")
                    ln = p.get("last_name", "")
                    bot.send_message(chat_id, f"👤 Получатель: {fn} {mn} {ln}")
                else:
                    bot.send_message(chat_id, "⚠ Получатели не найдены.")
        except requests.RequestException:
            bot.send_message(chat_id, "⚠ Ошибка при запросе получателя.")

    elif action == "products":
        try:
            parts = call.data.split(":")
            if len(parts) >= 3 and parts[0] == "products":
                order_id = parts[2]
            else:
                order_id = selected.get("id")

            if not order_id:
                bot.send_message(chat_id, "⚠ Данные заказа не найдены.")
                return

            resp = requests.get(
                f"https://b2b.devfedtex.ru/api/v1/orders/{order_id}/products",
                headers=headers,
                timeout=5
            )
            if resp.status_code != 200:
                bot.send_message(chat_id, "⚠ Не удалось получить список товаров.")
                return

            products = resp.json().get("data", {}).get("data", [])
            products = [pr for pr in products if pr.get("set_id") is None]

            if not products:
                bot.send_message(chat_id, "📭 В заказе нет отдельных товаров.")
                return

            lines = []
            total = Decimal('0')

            for pr in products:
                name = pr.get("name", "—")
                price_raw = pr.get("price", "0")
                qty_raw = pr.get("quantity", 1)

                price = parse_price_to_decimal(price_raw)
                try:
                    qty = int(float(qty_raw))
                except Exception:
                    qty = 1

                line_total = price * qty
                total += line_total

                def fmt(d):
                    return str(d.quantize(Decimal('1'))) if d == d.to_integral() else str(d.normalize())

                price_str = fmt(price)
                line_total_str = fmt(line_total)
                lines.append(f"• {name} — {price_str} ₽ x{qty} = {line_total_str} ₽")

            total_str = str(total.quantize(Decimal('1'))) if total == total.to_integral() else str(total.normalize())

            status_id = selected.get("status_id", "")
            status_text = STATUS_MAP.get(status_id, "Неизвестный статус")

            msg = "🛒 Товары:\n\n" + "\n".join(lines)
            msg += f"\n\n💰 Итого: {total_str} ₽"
            msg += f"\n💬 Статус: {status_text}"

            bot.send_message(chat_id, msg)

        except requests.RequestException:
            bot.send_message(chat_id, "⚠ Ошибка при запросе товаров.")
        except Exception as e:
            bot.send_message(chat_id, f"⚠ Внутренняя ошибка: {e}")

    elif action == "back":
        orders(call.message, page=state.get("page", 1))

# ================== ОБРАЩЕНИЯ ==================

# Показываем страницу обращений
@bot.message_handler(func=lambda message: message.text == "Обращения")
def tickets(message, page: int = 1):
    chat_id = message.chat.id
    token = user_token.get(chat_id)
    if not token:
        bot.send_message(chat_id, "❗ Вы не авторизованы. Пожалуйста, войдите в систему.")
        return

    headers = {"Authorization": f"Bearer {token}"}
    try:
        resp_json = _fetch_json(
            f"https://b2b.devfedtex.ru/api/v1/tickets?with=[\"status\"]&filter=[]&sort=[[\"created_at\",\"desc\"]]&page={page}&perpage={per_page}",
            headers=headers
        )
        if not resp_json:
            bot.send_message(chat_id, "⚠ Ошибка получения обращений. Попробуйте позже.")
            return

        tickets_data = resp_json.get("data", {}).get("data", [])
        if not tickets_data:
            kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
            kb.add(types.KeyboardButton("Вернуться"))
            kb.add(types.KeyboardButton("➕ Новое обращение"))
            bot.send_message(chat_id, "📭 У вас пока нет обращений.", reply_markup=kb)
            return

        user_state.setdefault(chat_id, {})
        user_state[chat_id].update({"page": page, "tickets": tickets_data})

        statuses_map = get_ticket_statuses_map(token)
        types_cache = {}

        text = f"📩 Обращения — страница {page}\n\n"
        for t in tickets_data:
            number = t.get("number") or "Без номера"
            type_id_local = t.get("type_id")
            if type_id_local:
                if type_id_local in types_cache:
                    type_name = types_cache[type_id_local]
                else:
                    type_name = get_ticket_type(type_id_local, token)
                    types_cache[type_id_local] = type_name
            else:
                type_name = "—"

            st = t.get("status") if isinstance(t.get("status"), dict) else {}
            status_uuid = st.get("status_id") or st.get("id") or t.get("status_id")
            status_name = statuses_map.get(status_uuid, "Неизвестный статус")

            updated = t.get("updated_at", "—")
            text += f"📌 {number}\n🏷 {type_name}\n💬 {status_name}\n📅 {updated}\n\n"

        user_state.setdefault(chat_id, {}).update({"page": page, "tickets": tickets_data})


        kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
        kb.add(types.KeyboardButton("Вернуться"))
        kb.add(types.KeyboardButton("➕ Новое обращение"))
        for t in tickets_data:
            label = t.get("number") if t.get("number") else t.get("id")
            kb.add(types.KeyboardButton(f"Обращение: {label}"))

        nav = []
        if page > 1:
            nav.append(types.KeyboardButton("⬅ .Назад"))
        if len(tickets_data) == per_page:
            nav.append(types.KeyboardButton("Вперед. ➡"))
        if nav:
            kb.row(*nav)

        bot.send_message(chat_id, text, reply_markup=kb)

    except Exception:
        bot.send_message(chat_id, "⚠ Ошибка соединения при получении обращений.")

# Навигация и выбор обращения (добавляем обработку "➕ Новое обращение")
@bot.message_handler(func=lambda message: message.text in ["⬅ .Назад", "Вперед. ➡","➕ Новое обращение"] or message.text.startswith("Обращение: "))
def tickets_navigation(message):
    chat_id = message.chat.id
    state = user_state.get(chat_id, {"page": 1})
    current_page = state.get("page", 1)

    if message.text == "⬅ .Назад":
        tickets(message, page=max(1, current_page - 1))
    elif message.text == "Вперед. ➡":
        tickets(message, page=current_page + 1)
    elif message.text == "➕ Новое обращение":
        user_comment_state[chat_id] = "new_ticket"
        bot.send_message(chat_id, "✍ Введите текст для нового обращения:")
    elif message.text.startswith("Обращение: "):
        _ticket_details_handler(message)


@bot.callback_query_handler(func=lambda call: call.data.startswith("add_comment:"))
def add_comment_start(call):
    chat_id = call.message.chat.id
    token = user_token.get(chat_id)
    if not token:
        bot.send_message(chat_id, "❗ Вы не авторизованы.")
        return

    ticket_id = call.data.split(":", 1)[1]
    user_comment_state[chat_id] = ticket_id
    bot.send_message(chat_id, f"✏ Напишите комментарий для обращения {ticket_id}:")

def _ticket_details_handler(message):
    chat_id = message.chat.id
    token = user_token.get(chat_id)
    if not token:
        bot.send_message(chat_id, "❗ Вы не авторизованы.")
        return

    key = message.text.replace("Обращение: ", "").strip()
    tickets_data = user_state.get(chat_id, {}).get("tickets", [])

    ticket = next((
        t for t in tickets_data
        if (t.get("number") and str(t.get("number")) == key) or str(t.get("id")) == key
    ), None)

    if not ticket:
        bot.send_message(chat_id, "⚠ Обращение не найдено в текущем списке. Обновите страницу или попробуйте заново.")
        return

    ticket_id = ticket.get("id")
    detail = get_ticket_detail_by_id(ticket_id, token)
    if not detail:
        bot.send_message(chat_id, "⚠ Не удалось загрузить подробности обращения.")
        return

    number = detail.get("number") or ticket.get("number") or ticket_id
    type_id_local = detail.get("type_id") or ticket.get("type_id")
    type_name = get_ticket_type(type_id_local, token) if type_id_local else "—"
    st = detail.get("status") if isinstance(detail.get("status"), dict) else {}
    status_uuid = st.get("status_id") or st.get("id") or detail.get("status_id") or ticket.get("status", {}).get("status_id")
    status_name = get_ticket_statuses_map(token).get(status_uuid, "Неизвестный статус") if status_uuid else "—"
    # client id (переименовали локальную переменную чтобы не путать с глобальным user_id dict)
    client_uid = detail.get("user_id") or detail.get("client_id") or ticket.get("user_id") or ticket.get("client_id")
    user_name = get_user_name(client_uid, token) if client_uid else "—"
    message_text = detail.get("message", "—")
    updated = detail.get("updated_at") or ticket.get("updated_at") or "—"

    text = (
        f"🆔 ID: {ticket_id}\n"
        f"👤 Клиент: {user_name}\n"
        f"🏷 Тип: {type_name}\n"
        f"💬 Статус: {status_name}\n"
        f"📅 Последнее изменение: {updated}\n\n"
        f"📝 Сообщение:\n{message_text}"
    )

    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("🔗 Открыть в браузере", url=f"https://b2b.devfedtex.ru/profile/ticket/{ticket_id}"))
    kb.add(types.InlineKeyboardButton("➕ Добавить комментарий", callback_data=f"add_comment:{ticket_id}"))
    kb.add(types.InlineKeyboardButton("👀 Посмотреть комментарии", callback_data=f"show_comments:{ticket_id}"))

    bot.send_message(chat_id, text, reply_markup=kb)

# Унифицированный обработчик ввода для комментариев и создания нового тикета
@bot.message_handler(func=lambda m: m.chat.id in user_comment_state)
def add_comment_finish(message):
    chat_id = message.chat.id
    token = user_token.get(chat_id)
    if not token:
        bot.send_message(chat_id, "❗ Вы не авторизованы.")
        # удаляем состояние на всякий случай
        user_comment_state.pop(chat_id, None)
        return

    state = user_comment_state.pop(chat_id, None)
    if not state:
        return

    text_input = message.text.strip()
    if not text_input:
        bot.send_message(chat_id, "⚠ Текст не может быть пустым.")
        return

    headers = {"Authorization": f"Bearer {token}"}

    # --- создание нового обращения ---
    if state == "new_ticket":
        payload = {
            "message": text_input,
            "type_id": "40ba58d7-b5c8-4cab-8352-9ec121305db9",  # фиксированный UUID формы
            "user_id": user_id.get(chat_id) or " ",
            "data": "[]"
        }
        try:
            resp = requests.post(
                f"https://b2b.devfedtex.ru/api/v1/tickets",
                headers=headers,
                json=payload,
                timeout=8
            )
            if resp.status_code == 200:
                data_ticket = resp.json().get("data", {}).get("ticket", {})
                number = data_ticket.get("number", "")
                bot.send_message(chat_id, f"✅ Обращение {number} успешно создано.")
                # возвращаемся к списку обращений (страница 1)
                tickets(message, page=1)
            else:
                bot.send_message(chat_id, f"⚠ Ошибка создания обращения: {resp.status_code}\n{resp.text}")
        except requests.RequestException:
            bot.send_message(chat_id, "⚠ Ошибка соединения при создании обращения.")
        return

    # --- добавление комментария к существующему тикету ---
    ticket_id = state
    payload = {
        "model_name": "Ticket",
        "model_id": ticket_id,
        "text": text_input,
        "private_level": 1
    }
    try:
        resp = requests.post(
            f"https://b2b.devfedtex.ru/api/v1/tickets/{ticket_id}/comments",
            headers=headers,
            json=payload,
            timeout=8
        )
        if resp.status_code == 200:
            bot.send_message(chat_id, "✅ Комментарий успешно добавлен.")

            # подтянем свежие комментарии
            try:
                get_resp = requests.get(
                    f"https://b2b.devfedtex.ru/api/v1/tickets/{ticket_id}/comments",
                    headers=headers,
                    timeout=8
                )
                if get_resp.status_code == 200:
                    comments = get_resp.json().get("data", [])
                    if comments:
                        last_comments = comments[-5:]  # показываем последние 5 для большей информативности
                        msg = "📝 Последние комментарии:\n\n"
                        for c in last_comments:
                            user_obj = c.get("user") or {}
                            uid = c.get("user_id")
                            # если это наш пользователь
                            if uid and uid == user_id.get(chat_id):
                                author = user_fio.get(chat_id, "Я")
                            else:
                                if user_obj:
                                    author = format_user_name(user_obj, uid)
                                else:
                                    # fallback: попытка получить имя по user_id
                                    try:
                                        author = get_user_name(uid, token) if uid else "Неизвестный"
                                    except Exception:
                                        author = f"ID {uid}" if uid else "Неизвестный"

                            text = c.get("text", "")
                            msg += f"👤 {author}:\n{text}\n\n"
                        bot.send_message(chat_id, msg.strip())
                    else:
                        bot.send_message(chat_id, "Комментариев пока нет.")
                else:
                    bot.send_message(chat_id, f"⚠ Ошибка получения комментариев: {get_resp.status_code}")
            except requests.RequestException:
                bot.send_message(chat_id, "⚠ Ошибка соединения при получении комментариев.")
        else:
            bot.send_message(chat_id, f"⚠ Ошибка при добавлении комментария: {resp.status_code}\n{resp.text}")
    except requests.RequestException:
        bot.send_message(chat_id, "⚠ Ошибка соединения при добавлении комментария.")

# Команда для просмотра комментариев
@bot.message_handler(commands=["comments"])
def show_comments(message):
    chat_id = message.chat.id
    token = user_token.get(chat_id)
    if not token:
        bot.send_message(chat_id, "❗ Сначала авторизуйтесь через /login")
        return

    try:
        ticket_id = message.text.split()[1]
    except IndexError:
        bot.send_message(chat_id, "⚠ Укажите ID заявки. Пример: `/comments 79da6032-...`")
        return

    headers = {"Authorization": f"Bearer {token}"}
    try:
        resp = requests.get(
            f"https://b2b.devfedtex.ru/api/v1/tickets/{ticket_id}/comments",
            headers=headers,
            timeout=8,
        )
        if resp.status_code == 200:
            comments = resp.json().get("data", [])
            if not comments:
                bot.send_message(chat_id, "Комментариев пока нет.")
                return

            msg = f"📝 Комментарии к заявке #{ticket_id}:\n\n"
            for c in comments[-5:]:
                user_obj = c.get("user") or {}
                uid = c.get("user_id")
                if uid and uid == user_id.get(chat_id):
                    author = user_fio.get(chat_id, "Я")
                else:
                    if user_obj:
                        author = format_user_name(user_obj, uid)
                    else:
                        try:
                            author = get_user_name(uid, token) if uid else "Неизвестный"
                        except Exception:
                            author = f"ID {uid}" if uid else "Неизвестный"

                text = c.get("text", "")
                msg += f"👤 {author}:\n{text}\n\n"

            bot.send_message(chat_id, msg.strip())
        else:
            bot.send_message(chat_id, f"⚠ Ошибка {resp.status_code}: {resp.text}")
    except requests.RequestException:
        bot.send_message(chat_id, "⚠ Ошибка соединения при получении комментариев.")

# Обработчик кнопки "Посмотреть комментарии" (inline)
@bot.callback_query_handler(func=lambda call: call.data.startswith("show_comments:"))
def callback_show_comments(call):
    chat_id = call.message.chat.id
    token = user_token.get(chat_id)
    if not token:
        bot.answer_callback_query(call.id, "❗ Авторизуйтесь через /login")
        return

    ticket_id = call.data.split(":")[1]
    headers = {"Authorization": f"Bearer {token}"}

    try:

        resp = requests.get(
            f"https://b2b.devfedtex.ru/api/v1/tickets/{ticket_id}/comments",
            headers=headers,
            timeout=8,
        )
        if resp.status_code == 200:
            comments = resp.json().get("data", [])
            if not comments:
                bot.send_message(chat_id, f"Комментариев к заявке #{ticket_id} пока нет.")
                return

            msg = f"📝 Комментарии к заявке #{ticket_id}:\n\n"
            for c in comments[-5:]:
                user_obj = c.get("user") or {}
                uid = c.get("user_id")
                if uid and uid == user_id.get(chat_id):
                    author = user_fio.get(chat_id, "Я")
                else:
                    if user_obj:
                        author = format_user_name(user_obj, uid)
                    else:
                        try:
                            author = get_user_name(uid, token) if uid else "Неизвестный"
                        except Exception:
                            author = f"ID {uid}" if uid else "Неизвестный"

                text = c.get("text", "")
                msg += f"👤 {author}:\n{text}\n\n"

            bot.send_message(chat_id, msg.strip())
        else:
            bot.send_message(chat_id, f"⚠ Ошибка {resp.status_code}: {resp.text}")
    except requests.RequestException:
        bot.send_message(chat_id, "⚠ Ошибка соединения при получении комментариев.")

@bot.message_handler(func=lambda message: message.text == "Вернуться")
def go_back_to_menu(message):
    chat_id = message.chat.id

    # гарантируем, что состояние существует
    user_state.setdefault(chat_id, {})

    # проверяем признак администратора
    is_admin = user_state[chat_id].get("is_admin", False)

    # восстанавливаем главное меню по роли
    if is_admin:
        bot.send_message(
            chat_id,
            "🔙 Возврат в главное меню администратора.",
            reply_markup=main_user_menu(is_admin=True)
        )
    else:
        bot.send_message(
            chat_id,
            "🔙 Возврат в панель пользователя.",
            reply_markup=main_user_menu(is_admin=False)
        )
        
def save_chat_id(chat_id):
    """Сохраняет chat_id в файл, если его там ещё нет."""
    with open('chats.txt', 'a+') as file:
        file.seek(0)
        existing_ids = {line.strip() for line in file.readlines()}
        if str(chat_id) not in existing_ids:
            file.write(f"{chat_id}\n")

@bot.message_handler(func=lambda message: message.text == "Рассылка")
def ask_broadcast_message(message):
    chat_id = message.chat.id
    if not user_state.get(chat_id, {}).get("is_admin"):
        bot.send_message(chat_id, "❌ У вас нет прав администратора.")
        return

    bot.send_message(chat_id, "✉️ Введите текст сообщения для рассылки:")
    bot.register_next_step_handler(message, send_broadcast_message)


# 🔹 Отправка рассылки всем пользователям
def send_broadcast_message(message):
    chat_id = message.chat.id
    text_to_send = message.text.strip()

    if not text_to_send:
        bot.send_message(chat_id, "⚠️ Сообщение не может быть пустым.")
        return

    # читаем уникальные chat_id
    with open('chats.txt', 'r') as file:
        unique_ids = {line.strip() for line in file.readlines()}

    sent_count = 0
    for user_id in unique_ids:
        try:
            bot.send_message(user_id, text_to_send)
            sent_count += 1
        except Exception as e:
            print(f"❌ Ошибка при отправке пользователю {user_id}: {e}")

    bot.send_message(chat_id, f"✅ Рассылка завершена. Сообщение отправлено {sent_count} пользователям.")
bot.polling(none_stop=True)
