# FAYZ BARAKA — учёт товаров и касса

Закрытый сайт для строймагазина: продажа (по количеству или по сумме), скидка, продажа в долг и раздел должников,
быстрый приход, конструктор товаров с любыми единицами (кг/г/т, м/см, шт, мешок, лист…) и фото.

Python 3 · Flask · PostgreSQL (локально SQLite).

## Запуск на Railway
1. New Project → **Deploy from GitHub repo** → выбрать этот репозиторий.
2. В проекте: **+ Create → Database → PostgreSQL**.
3. В сервисе сайта → **Variables** добавить:
   - `DATABASE_URL` = `${{Postgres.DATABASE_URL}}`
   - `SECRET_KEY` = любая длинная случайная строка
   - `ADMIN_USERNAME` = логин владельца
   - `ADMIN_PASSWORD` = пароль владельца
   - (необязательно) `TZ_OFFSET_HOURS` = `5` (Ташкент)
4. **Settings → Networking → Generate Domain** — получить адрес сайта.

Логин/пароль берутся из переменных при первом запуске, потом меняются в разделе «Настройки».
Если забыли пароль: поставить `ADMIN_RESET=1`, перезапустить, войти и затем удалить `ADMIN_RESET`.

## Локально
```
pip install -r requirements.txt
python app.py      # http://127.0.0.1:5000  (admin / admin123)
```
