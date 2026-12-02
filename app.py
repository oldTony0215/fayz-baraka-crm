"""FAYZ BARAKA — учёт товаров и касса для строймагазина."""
import io
import os
import secrets
import time
from datetime import datetime, date, timedelta
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation
from functools import wraps

from flask import (Flask, render_template, request, redirect, url_for, session,
                   flash, jsonify, abort, Response, g)
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import func, or_
from sqlalchemy.orm import deferred
from werkzeug.security import generate_password_hash, check_password_hash

# ---------------------------------------------------------------- config
app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or "dev-" + "change-me"
db_url = os.environ.get("DATABASE_URL", "sqlite:///fayz.db")
for _pfx in ("postgres://", "postgresql://"):
    if db_url.startswith(_pfx):
        db_url = "postgresql+psycopg2://" + db_url[len(_pfx):]
app.config["SQLALCHEMY_DATABASE_URI"] = db_url
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True}
app.config["MAX_CONTENT_LENGTH"] = 15 * 1024 * 1024
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)
if os.environ.get("RAILWAY_ENVIRONMENT") or os.environ.get("SECURE_COOKIES"):
    app.config["SESSION_COOKIE_SECURE"] = True

db = SQLAlchemy(app)

# Типы единиц: базовая единица и стандартные единицы с коэффициентом к базовой
UNIT_KINDS = {
    "weight": {"label": "По весу", "base": "кг", "units": [("г", "0.001"), ("кг", "1"), ("т", "1000")]},
    "length": {"label": "По длине", "base": "м", "units": [("см", "0.01"), ("м", "1")]},
    "piece": {"label": "Штучно", "base": "шт", "units": [("шт", "1")]},
    "area": {"label": "Площадь", "base": "м²", "units": [("м²", "1")]},
    "volume": {"label": "Объём", "base": "м³", "units": [("л", "0.001"), ("м³", "1")]},
    "liquid": {"label": "Литры", "base": "л", "units": [("мл", "0.001"), ("л", "1")]},
}


# ---------------------------------------------------------------- models
class Setting(db.Model):
    key = db.Column(db.String(64), primary_key=True)
    value = db.Column(db.Text)


class Product(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False, index=True)
    category = db.Column(db.String(100), default="", index=True)
    code = db.Column(db.String(64), default="")
    kind = db.Column(db.String(20), default="piece")
    base_unit = db.Column(db.String(20), default="шт")
    price = db.Column(db.Numeric(16, 2), default=0)        # цена продажи за 1 базовую единицу
    cost = db.Column(db.Numeric(16, 2), default=0)         # закупочная цена за 1 базовую единицу
    stock = db.Column(db.Numeric(16, 3), default=0)        # остаток в базовых единицах
    min_stock = db.Column(db.Numeric(16, 3), default=0)
    active = db.Column(db.Boolean, default=True)
    photo = deferred(db.Column(db.LargeBinary))
    has_photo = db.Column(db.Boolean, default=False)
    photo_ver = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    units = db.relationship("ProductUnit", backref="product", cascade="all, delete-orphan",
                            order_by="ProductUnit.factor")

    def unit_list(self):
        res = []
        for u in self.units:
            res.append({"id": u.id, "name": u.name, "factor": float(u.factor),
                        "price": float(u.unit_price())})
        if not res:
            res.append({"id": 0, "name": self.base_unit, "factor": 1.0, "price": float(self.price or 0)})
        return res

    def to_json(self):
        return {"id": self.id, "name": self.name, "category": self.category or "",
                "code": self.code or "", "base_unit": self.base_unit,
                "price": float(self.price or 0), "cost": float(self.cost or 0),
                "stock": float(self.stock or 0),
                "photo": url_for("photo", pid=self.id, v=self.photo_ver) if self.has_photo else None,
                "units": self.unit_list()}


class ProductUnit(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey("product.id"), nullable=False)
    name = db.Column(db.String(30), nullable=False)
    factor = db.Column(db.Numeric(16, 6), nullable=False, default=1)  # сколько базовых единиц в 1 такой
    price = db.Column(db.Numeric(16, 2))  # своя цена (необязательно)

    def unit_price(self):
        if self.price is not None and self.price > 0:
            return Decimal(self.price)
        return Decimal(self.product.price or 0) * Decimal(self.factor)


class Sale(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    subtotal = db.Column(db.Numeric(16, 2), default=0)
    discount = db.Column(db.Numeric(16, 2), default=0)
    total = db.Column(db.Numeric(16, 2), default=0)
    paid = db.Column(db.Numeric(16, 2), default=0)       # оплачено всего (включая погашения долга)
    is_debt = db.Column(db.Boolean, default=False, index=True)
    customer = db.Column(db.String(120), default="")
    phone = db.Column(db.String(40), default="", index=True)
    due_date = db.Column(db.Date)
    note = db.Column(db.Text, default="")
    canceled = db.Column(db.Boolean, default=False)
    items = db.relationship("SaleItem", backref="sale", cascade="all, delete-orphan")
    payments = db.relationship("Payment", backref="sale", cascade="all, delete-orphan",
                               order_by="Payment.created_at")

    @property
    def remaining(self):
        return max(Decimal(self.total or 0) - Decimal(self.paid or 0), Decimal(0))


class SaleItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    sale_id = db.Column(db.Integer, db.ForeignKey("sale.id"), nullable=False)
    product_id = db.Column(db.Integer, db.ForeignKey("product.id"))
    name = db.Column(db.String(200))
    unit = db.Column(db.String(30))
    qty = db.Column(db.Numeric(16, 3))
    qty_base = db.Column(db.Numeric(16, 3))
    price = db.Column(db.Numeric(16, 2))   # цена за единицу продажи
    amount = db.Column(db.Numeric(16, 2))
    product = db.relationship("Product")


class Payment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    sale_id = db.Column(db.Integer, db.ForeignKey("sale.id"), nullable=False)
    amount = db.Column(db.Numeric(16, 2))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    note = db.Column(db.String(200), default="")


class Receipt(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    supplier = db.Column(db.String(150), default="")
    note = db.Column(db.Text, default="")
    total = db.Column(db.Numeric(16, 2), default=0)
    items = db.relationship("ReceiptItem", backref="receipt", cascade="all, delete-orphan")


class ReceiptItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    receipt_id = db.Column(db.Integer, db.ForeignKey("receipt.id"), nullable=False)
    product_id = db.Column(db.Integer, db.ForeignKey("product.id"))
    name = db.Column(db.String(200))
    unit = db.Column(db.String(30))
    qty = db.Column(db.Numeric(16, 3))
    qty_base = db.Column(db.Numeric(16, 3))
    cost = db.Column(db.Numeric(16, 2))    # цена закупки за единицу
    amount = db.Column(db.Numeric(16, 2))


# ---------------------------------------------------------------- helpers
def D(v, default="0"):
    if v is None or v == "":
        return Decimal(default)
    try:
        return Decimal(str(v).replace(" ", "").replace(" ", "").replace(",", "."))
    except InvalidOperation:
        return Decimal(default)


def money_round(v):
    return Decimal(v).quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def tz_offset():
    return timedelta(hours=int(os.environ.get("TZ_OFFSET_HOURS", "5")))  # Ташкент UTC+5


def local(dt):
    return dt + tz_offset() if dt else dt


def today_range():
    now_local = datetime.utcnow() + tz_offset()
    start_local = datetime(now_local.year, now_local.month, now_local.day)
    start = start_local - tz_offset()
    return start, start + timedelta(days=1)


@app.template_filter("money")
def money_filter(v):
    v = money_round(D(v))
    return f"{int(v):,}".replace(",", " ")


@app.template_filter("qty")
def qty_filter(v):
    v = D(v).quantize(Decimal("0.001"))
    s = f"{v:f}".rstrip("0").rstrip(".") if "." in f"{v:f}" else f"{v:f}"
    return s or "0"


@app.template_filter("dt")
def dt_filter(v):
    return local(v).strftime("%d.%m.%Y %H:%M") if v else ""


@app.template_filter("d")
def d_filter(v):
    return v.strftime("%d.%m.%Y") if v else ""


def get_setting(key, default=None):
    s = db.session.get(Setting, key)
    return s.value if s else default


def set_setting(key, value):
    s = db.session.get(Setting, key)
    if not s:
        s = Setting(key=key)
        db.session.add(s)
    s.value = value


def login_required(f):
    @wraps(f)
    def wrapper(*a, **kw):
        if not session.get("uid"):
            if request.path.startswith("/api/"):
                return jsonify({"error": "auth"}), 401
            return redirect(url_for("login", next=request.path))
        return f(*a, **kw)
    return wrapper


@app.before_request
def csrf_protect():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    if request.method == "POST":
        token = request.headers.get("X-CSRF") or request.form.get("csrf")
        if not token or not secrets.compare_digest(token, session["csrf"]):
            abort(400, "CSRF")


@app.context_processor
def inject():
    return {"csrf": session.get("csrf", ""), "UNIT_KINDS": UNIT_KINDS,
            "shop_name": "FAYZ BARAKA", "now_local": datetime.utcnow() + tz_offset()}


def save_photo(product, file):
    if not file or not file.filename:
        return
    try:
        from PIL import Image, ImageOps
        img = Image.open(file.stream)
        img = ImageOps.exif_transpose(img).convert("RGB")
        img.thumbnail((800, 800))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=82, optimize=True)
        product.photo = buf.getvalue()
        product.has_photo = True
        product.photo_ver = (product.photo_ver or 0) + 1
    except Exception:
        flash("Не удалось прочитать фото — выберите JPG или PNG", "error")


# ---------------------------------------------------------------- auth
_failed = {}


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        ip = request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0]
        cnt, ts = _failed.get(ip, (0, 0))
        if cnt >= 5 and time.time() - ts < 300:
            flash("Слишком много попыток. Подождите 5 минут.", "error")
            return render_template("login.html")
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        if username == get_setting("admin_user") and check_password_hash(get_setting("admin_hash", ""), password):
            _failed.pop(ip, None)
            session.clear()
            session.permanent = True
            session["uid"] = 1
            session["csrf"] = secrets.token_hex(16)
            nxt = request.args.get("next", "")
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("pos"))
        _failed[ip] = (cnt + 1, time.time())
        time.sleep(0.7)
        flash("Неверный логин или пароль", "error")
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/settings", methods=["GET", "POST"])
@login_required
def settings():
    if request.method == "POST":
        cur = request.form.get("current", "")
        if not check_password_hash(get_setting("admin_hash", ""), cur):
            flash("Текущий пароль неверный", "error")
        else:
            new_user = request.form.get("username", "").strip() or get_setting("admin_user")
            new_pass = request.form.get("password", "")
            if new_pass and len(new_pass) < 6:
                flash("Пароль должен быть не короче 6 символов", "error")
            else:
                set_setting("admin_user", new_user)
                if new_pass:
                    set_setting("admin_hash", generate_password_hash(new_pass))
                db.session.commit()
                flash("Сохранено", "ok")
        return redirect(url_for("settings"))
    return render_template("settings.html", admin_user=get_setting("admin_user"))


# ---------------------------------------------------------------- dashboard
@app.route("/")
@login_required
def index():
    return redirect(url_for("pos"))


@app.route("/dashboard")
@login_required
def dashboard():
    start, end = today_range()
    q = Sale.query.filter(Sale.created_at >= start, Sale.created_at < end, Sale.canceled.is_(False))
    today_sales = q.count()
    today_total = q.with_entities(func.coalesce(func.sum(Sale.total), 0)).scalar()
    today_disc = q.with_entities(func.coalesce(func.sum(Sale.discount), 0)).scalar()
    paid_today = (db.session.query(func.coalesce(func.sum(Payment.amount), 0))
                  .filter(Payment.created_at >= start, Payment.created_at < end).scalar())
    debt_total = (db.session.query(func.coalesce(func.sum(Sale.total - Sale.paid), 0))
                  .filter(Sale.is_debt.is_(True), Sale.canceled.is_(False), Sale.total > Sale.paid).scalar())
    debtors = (Sale.query.filter(Sale.is_debt.is_(True), Sale.canceled.is_(False), Sale.total > Sale.paid).count())
    low = (Product.query.filter(Product.active.is_(True), Product.stock <= Product.min_stock)
           .order_by(Product.stock).limit(30).all())
    week = []
    for i in range(6, -1, -1):
        s = start - timedelta(days=i)
        e = s + timedelta(days=1)
        v = (db.session.query(func.coalesce(func.sum(Sale.total), 0))
             .filter(Sale.created_at >= s, Sale.created_at < e, Sale.canceled.is_(False)).scalar())
        week.append({"day": local(s).strftime("%d.%m"), "total": float(v or 0)})
    top = (db.session.query(SaleItem.name, func.sum(SaleItem.amount).label("s"))
           .join(Sale).filter(Sale.created_at >= start - timedelta(days=30), Sale.canceled.is_(False))
           .group_by(SaleItem.name).order_by(func.sum(SaleItem.amount).desc()).limit(8).all())
    return render_template("dashboard.html", today_sales=today_sales, today_total=today_total,
                           today_disc=today_disc, paid_today=paid_today, debt_total=debt_total,
                           debtors=debtors, low=low, week=week, top=top)


# ---------------------------------------------------------------- products
@app.route("/products")
@login_required
def products():
    q = request.args.get("q", "").strip()
    cat = request.args.get("cat", "")
    query = Product.query.filter(Product.active.is_(True))
    if q:
        like = f"%{q}%"
        query = query.filter(or_(Product.name.ilike(like), Product.code.ilike(like)))
    if cat:
        query = query.filter(Product.category == cat)
    items = query.order_by(Product.category, Product.name).all()
    cats = [c[0] for c in db.session.query(Product.category).filter(Product.active.is_(True))
            .distinct().order_by(Product.category).all() if c[0]]
    return render_template("products.html", items=items, cats=cats, q=q, cat=cat)


def _apply_product_form(p):
    f = request.form
    p.name = f.get("name", "").strip()[:200]
    p.category = f.get("category", "").strip()[:100]
    p.code = f.get("code", "").strip()[:64]
    p.kind = f.get("kind", "piece") if f.get("kind") in UNIT_KINDS or f.get("kind") == "custom" else "piece"
    p.base_unit = (f.get("base_unit", "").strip() or UNIT_KINDS.get(p.kind, {}).get("base", "шт"))[:20]
    p.price = D(f.get("price"))
    p.cost = D(f.get("cost"))
    p.min_stock = D(f.get("min_stock"))
    names = f.getlist("unit_name")
    factors = f.getlist("unit_factor")
    prices = f.getlist("unit_price")
    ids = f.getlist("unit_id")
    existing = {str(u.id): u for u in p.units}
    keep = []
    seen = set()
    for i, name in enumerate(names):
        name = name.strip()[:30]
        fac = D(factors[i] if i < len(factors) else "1", "1")
        if not name or fac <= 0 or name in seen:
            continue
        seen.add(name)
        pr = D(prices[i] if i < len(prices) else "")
        uid = ids[i] if i < len(ids) else ""
        u = existing.get(uid) or ProductUnit()
        u.name, u.factor, u.price = name, fac, (pr if pr > 0 else None)
        keep.append(u)
    if p.base_unit not in seen:
        keep.insert(0, ProductUnit(name=p.base_unit, factor=Decimal(1)))
    p.units = keep


@app.route("/products/new", methods=["GET", "POST"])
@app.route("/products/<int:pid>/edit", methods=["GET", "POST"])
@login_required
def product_form(pid=None):
    p = db.session.get(Product, pid) if pid else None
    if pid and not p:
        abort(404)
    if request.method == "POST":
        is_new = p is None
        if is_new:
            p = Product(stock=0)
            db.session.add(p)
        _apply_product_form(p)
        if not p.name:
            flash("Введите название товара", "error")
            db.session.rollback()
            return redirect(request.url)
        if is_new:
            p.stock = D(request.form.get("stock"))
        save_photo(p, request.files.get("photo"))
        if request.form.get("remove_photo") == "1":
            p.photo, p.has_photo = None, False
        db.session.commit()
        flash(f"Товар «{p.name}» сохранён", "ok")
        if request.form.get("again") == "1":
            return redirect(url_for("product_form", copy=p.id))
        return redirect(url_for("products"))
    copy = None
    if not p and request.args.get("copy"):
        copy = db.session.get(Product, int(request.args["copy"]))
    cats = [c[0] for c in db.session.query(Product.category).distinct().all() if c[0]]
    src = p or copy
    units_json = [{"id": u.id, "name": u.name, "factor": float(u.factor),
                   "price": float(u.price) if u.price else ""} for u in src.units] if src else []
    return render_template("product_form.html", p=p, copy=copy, cats=cats, units_json=units_json)


@app.route("/products/<int:pid>/delete", methods=["POST"])
@login_required
def product_delete(pid):
    p = db.session.get(Product, pid) or abort(404)
    p.active = False
    db.session.commit()
    flash(f"Товар «{p.name}» удалён", "ok")
    return redirect(url_for("products"))


@app.route("/photo/<int:pid>")
@login_required
def photo(pid):
    p = db.session.get(Product, pid)
    if not p or not p.has_photo or not p.photo:
        abort(404)
    resp = Response(p.photo, mimetype="image/jpeg")
    resp.headers["Cache-Control"] = "private, max-age=31536000"
    return resp


@app.route("/api/products")
@login_required
def api_products():
    items = Product.query.filter(Product.active.is_(True)).order_by(Product.name).all()
    return jsonify([p.to_json() for p in items])


# ---------------------------------------------------------------- POS
@app.route("/pos")
@login_required
def pos():
    return render_template("pos.html")


@app.route("/api/sale", methods=["POST"])
@login_required
def api_sale():
    data = request.get_json(force=True) or {}
    items = data.get("items") or []
    if not items:
        return jsonify({"error": "Корзина пуста"}), 400
    sale = Sale()
    subtotal = Decimal(0)
    for it in items:
        p = db.session.get(Product, int(it.get("product_id", 0)))
        if not p:
            return jsonify({"error": "Товар не найден"}), 400
        unit = next((u for u in p.units if u.id == int(it.get("unit_id") or 0)), None)
        factor = Decimal(unit.factor) if unit else Decimal(1)
        uprice = unit.unit_price() if unit else Decimal(p.price or 0)
        qty = D(it.get("qty"))
        if qty <= 0:
            continue
        amount = D(it.get("amount"))
        if amount <= 0:
            amount = money_round(qty * uprice)
        qty_base = (qty * factor).quantize(Decimal("0.001"))
        p.stock = Decimal(p.stock or 0) - qty_base
        sale.items.append(SaleItem(product_id=p.id, name=p.name, unit=unit.name if unit else p.base_unit,
                                   qty=qty.quantize(Decimal("0.001")), qty_base=qty_base,
                                   price=uprice, amount=amount))
        subtotal += amount
    if not sale.items:
        return jsonify({"error": "Корзина пуста"}), 400
    discount = min(max(money_round(D(data.get("discount"))), Decimal(0)), subtotal)
    total = subtotal - discount
    sale.subtotal, sale.discount, sale.total = subtotal, discount, total
    sale.note = (data.get("note") or "")[:500]
    if data.get("debt"):
        paid = min(max(money_round(D(data.get("paid"))), Decimal(0)), total)
        phone = (data.get("phone") or "").strip()
        customer = (data.get("customer") or "").strip()
        if paid < total and not phone and not customer:
            return jsonify({"error": "Для долга укажите имя или телефон"}), 400
        sale.is_debt = paid < total
        sale.paid = paid
        sale.customer, sale.phone = customer[:120], phone[:40]
        if data.get("due_date"):
            try:
                sale.due_date = date.fromisoformat(data["due_date"])
            except ValueError:
                pass
        if paid > 0:
            sale.payments.append(Payment(amount=paid, note="При покупке"))
    else:
        sale.paid = total
        sale.customer = (data.get("customer") or "").strip()[:120]
    db.session.add(sale)
    db.session.commit()
    return jsonify({"ok": True, "id": sale.id, "url": url_for("sale_view", sid=sale.id)})


@app.route("/sales")
@login_required
def sales():
    day = request.args.get("day")
    try:
        d = date.fromisoformat(day) if day else (datetime.utcnow() + tz_offset()).date()
    except ValueError:
        d = (datetime.utcnow() + tz_offset()).date()
    start = datetime(d.year, d.month, d.day) - tz_offset()
    end = start + timedelta(days=1)
    items = Sale.query.filter(Sale.created_at >= start, Sale.created_at < end).order_by(Sale.id.desc()).all()
    ok = [s for s in items if not s.canceled]
    totals = {"count": len(ok), "total": sum((s.total for s in ok), Decimal(0)),
              "discount": sum((s.discount for s in ok), Decimal(0)),
              "debt": sum((s.remaining for s in ok if s.is_debt), Decimal(0))}
    return render_template("sales.html", items=items, d=d, totals=totals,
                           prev=(d - timedelta(days=1)).isoformat(), next=(d + timedelta(days=1)).isoformat())


@app.route("/sales/<int:sid>")
@login_required
def sale_view(sid):
    s = db.session.get(Sale, sid) or abort(404)
    return render_template("sale.html", s=s)


@app.route("/sales/<int:sid>/cancel", methods=["POST"])
@login_required
def sale_cancel(sid):
    s = db.session.get(Sale, sid) or abort(404)
    if not s.canceled:
        for it in s.items:
            if it.product:
                it.product.stock = Decimal(it.product.stock or 0) + Decimal(it.qty_base or 0)
        s.canceled = True
        db.session.commit()
        flash(f"Продажа №{s.id} отменена, товар возвращён на склад", "ok")
    return redirect(url_for("sale_view", sid=sid))


# ---------------------------------------------------------------- debtors
@app.route("/debtors")
@login_required
def debtors():
    q = request.args.get("q", "").strip()
    query = Sale.query.filter(Sale.is_debt.is_(True), Sale.canceled.is_(False), Sale.total > Sale.paid)
    if q:
        like = f"%{q}%"
        query = query.filter(or_(Sale.customer.ilike(like), Sale.phone.ilike(like)))
    items = query.order_by(Sale.due_date.is_(None), Sale.due_date, Sale.id).all()
    groups = {}
    for s in items:
        key = s.phone or s.customer or f"#{s.id}"
        g_ = groups.setdefault(key, {"customer": s.customer, "phone": s.phone, "sales": [], "debt": Decimal(0),
                                     "overdue": False, "due": None})
        g_["sales"].append(s)
        g_["debt"] += s.remaining
        if s.customer and not g_["customer"]:
            g_["customer"] = s.customer
        if s.due_date:
            if not g_["due"] or s.due_date < g_["due"]:
                g_["due"] = s.due_date
    today = (datetime.utcnow() + tz_offset()).date()
    for g_ in groups.values():
        g_["overdue"] = bool(g_["due"] and g_["due"] < today)
    total = sum((g_["debt"] for g_ in groups.values()), Decimal(0))
    ordered = sorted(groups.values(), key=lambda x: (not x["overdue"], x["due"] or date.max))
    return render_template("debtors.html", groups=ordered, total=total, q=q, today=today)


@app.route("/sales/<int:sid>/pay", methods=["POST"])
@login_required
def sale_pay(sid):
    s = db.session.get(Sale, sid) or abort(404)
    amount = min(money_round(D(request.form.get("amount"))), s.remaining)
    if amount > 0:
        s.paid = Decimal(s.paid or 0) + amount
        s.payments.append(Payment(amount=amount, note=request.form.get("note", "")[:200]))
        if request.form.get("due_date"):
            try:
                s.due_date = date.fromisoformat(request.form["due_date"])
            except ValueError:
                pass
        db.session.commit()
        flash(f"Принято {money_filter(amount)} сум. Осталось {money_filter(s.remaining)} сум", "ok")
    nxt = request.form.get("next", "")
    return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("sale_view", sid=sid))


# ---------------------------------------------------------------- receiving
@app.route("/receive")
@login_required
def receive():
    recent = Receipt.query.order_by(Receipt.id.desc()).limit(15).all()
    return render_template("receive.html", recent=recent)


@app.route("/api/receive", methods=["POST"])
@login_required
def api_receive():
    data = request.get_json(force=True) or {}
    r = Receipt(supplier=(data.get("supplier") or "")[:150], note=(data.get("note") or "")[:500])
    total = Decimal(0)
    for it in data.get("items") or []:
        p = db.session.get(Product, int(it.get("product_id", 0)))
        qty = D(it.get("qty"))
        if not p or qty <= 0:
            continue
        unit = next((u for u in p.units if u.id == int(it.get("unit_id") or 0)), None)
        factor = Decimal(unit.factor) if unit else Decimal(1)
        qty_base = (qty * factor).quantize(Decimal("0.001"))
        cost = D(it.get("cost"))
        amount = money_round(qty * cost)
        p.stock = Decimal(p.stock or 0) + qty_base
        if cost > 0:
            p.cost = (cost / factor).quantize(Decimal("0.01"))
        new_price = D(it.get("new_price"))
        if new_price > 0:
            p.price = new_price
        r.items.append(ReceiptItem(product_id=p.id, name=p.name, unit=unit.name if unit else p.base_unit,
                                   qty=qty, qty_base=qty_base, cost=cost, amount=amount))
        total += amount
    if not r.items:
        return jsonify({"error": "Добавьте товары"}), 400
    r.total = total
    db.session.add(r)
    db.session.commit()
    return jsonify({"ok": True, "id": r.id})


@app.route("/receive/<int:rid>")
@login_required
def receipt_view(rid):
    r = db.session.get(Receipt, rid) or abort(404)
    return render_template("receipt.html", r=r)


# ---------------------------------------------------------------- init
def init_db():
    with app.app_context():
        db.create_all()
        if not get_setting("admin_user"):
            set_setting("admin_user", os.environ.get("ADMIN_USERNAME", "admin"))
            set_setting("admin_hash", generate_password_hash(os.environ.get("ADMIN_PASSWORD", "admin123")))
            db.session.commit()
        elif os.environ.get("ADMIN_RESET") == "1":
            set_setting("admin_user", os.environ.get("ADMIN_USERNAME", "admin"))
            set_setting("admin_hash", generate_password_hash(os.environ.get("ADMIN_PASSWORD", "admin123")))
            db.session.commit()


init_db()

if __name__ == "__main__":
    app.run(debug=True, port=int(os.environ.get("PORT", 5000)))
