
from flask import (
    Flask, render_template, request, redirect, url_for, flash, render_template_string
)
from flask_sqlalchemy import SQLAlchemy
from werkzeug.utils import secure_filename
from PIL import Image, ImageOps, ImageDraw, ImageFont
from sqlalchemy import or_
from qrcode.constants import ERROR_CORRECT_H
import qrcode
import os, uuid, re

# ---------- пути / конфиг ----------
BASE_DIR   = os.path.abspath(os.path.dirname(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
UPLOAD_DIR = os.path.join(STATIC_DIR, "uploads")
QR_DIR     = os.path.join(STATIC_DIR, "qr")

ALLOWED_EXTENSIONS = {"jpg", "jpeg", "png", "gif", "webp"}

app = Flask(__name__)
app.config["SQLALCHEMY_DATABASE_URI"]        = "sqlite:///" + os.path.join(BASE_DIR, "data.db")
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SECRET_KEY"]                     = "change-me"

db = SQLAlchemy(app)

# ---------- модели ----------
box_tags = db.Table(
    "box_tags",
    db.Column("box_id", db.Integer, db.ForeignKey("boxes.id"), primary_key=True),
    db.Column("tag_id", db.Integer, db.ForeignKey("tags.id"), primary_key=True),
)

class Box(db.Model):
    __tablename__ = "boxes"
    id          = db.Column(db.Integer, primary_key=True)
    name        = db.Column(db.String(255), nullable=False)
    contents    = db.Column(db.Text, nullable=True)       # описание НЕобязательное
    qr_filename = db.Column(db.String(255), nullable=True)
    photos      = db.relationship("Photo", backref="box", cascade="all, delete-orphan")
    tags        = db.relationship("Tag", secondary=box_tags, back_populates="boxes")

class Photo(db.Model):
    __tablename__ = "photos"
    id       = db.Column(db.Integer, primary_key=True)
    filename = db.Column(db.String(255), nullable=False)
    box_id   = db.Column(db.Integer, db.ForeignKey("boxes.id"), nullable=False)

class Tag(db.Model):
    __tablename__ = "tags"
    id    = db.Column(db.Integer, primary_key=True)
    name  = db.Column(db.String(64), unique=True, nullable=False, index=True)
    boxes = db.relationship("Box", secondary=box_tags, back_populates="tags")

# ---------- утилиты ----------
def ensure_dirs():
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    os.makedirs(QR_DIR, exist_ok=True)

def allowed_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS

def save_image(file_storage, max_px=1600) -> str | None:
    """Сохраняем картинку с авто-поворотом по EXIF и лёгким сжатием. Возвращаем имя файла в uploads."""
    if not file_storage or not file_storage.filename:
        return None
    filename = secure_filename(file_storage.filename)
    ext = filename.rsplit(".", 1)[-1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        return None

    unique = f"{uuid.uuid4().hex}.{ext}"
    path = os.path.join(UPLOAD_DIR, unique)

    img = Image.open(file_storage.stream)
    try:
        img = ImageOps.exif_transpose(img)  # важен для iPhone
    except Exception:
        pass

    if ext in {"jpg", "jpeg"} and img.mode != "RGB":
        img = img.convert("RGB")

    img.thumbnail((max_px, max_px))
    if ext in {"jpg", "jpeg"}:
        img.save(path, quality=85, optimize=True)
    else:
        img.save(path)
    return unique

_TAG_RE = re.compile(r"[^\w\-]+", re.UNICODE)  # буквы/цифры/_/-
def parse_tags(raw: str | None) -> list[str]:
    if not raw:
        return []
    parts = re.split(r"[,\s;]+", raw.strip())
    cleaned, seen, result = [], set(), []
    for p in parts:
        p = _TAG_RE.sub("", p.lower())
        if p:
            cleaned.append(p)
    for t in cleaned:
        if t not in seen:
            seen.add(t); result.append(t)
    return result

def set_box_tags(box: Box, tag_names: list[str]) -> None:
    tags = []
    for name in tag_names:
        t = Tag.query.filter_by(name=name).first()
        if not t:
            t = Tag(name=name)
            db.session.add(t)
        tags.append(t)
    box.tags = tags  # полная замена

def _load_font(sz: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for name in ("DejaVuSans-Bold.ttf", "DejaVuSans.ttf", "Arial.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(name, sz)
        except Exception:
            continue
    return ImageFont.load_default()

def generate_qr_for_box(box_id: int) -> str:
    """QR с номером коробки в центре (идеальное центрирование)."""
    ensure_dirs()
    url = url_for("view_box", box_id=box_id, _external=True)

    # QR с высокой коррекцией ошибок — центр закрываем «логотипом»
    qr = qrcode.QRCode(version=None, error_correction=ERROR_CORRECT_H, box_size=10, border=4)
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white").convert("RGB")

    w, h = img.size
    side = int(min(w, h) * 0.28)  # ~28% стороны под плашку
    x0, y0 = (w - side) // 2, (h - side) // 2
    x1, y1 = x0 + side, y0 + side
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2  # геометрический центр плашки

    draw = ImageDraw.Draw(img)

    # Скруглённая белая плашка
    radius = max(6, side // 6)
    try:
        draw.rounded_rectangle([x0, y0, x1, y1], radius=radius, fill="white", outline="black", width=2)
    except Exception:
        draw.rectangle([x0, y0, x1, y1], fill="white", outline="black", width=2)

    # Подбираем размер цифры так, чтобы уложилась в плашку с отступами
    label = str(box_id)
    pad = int(side * 0.18)
    max_w, max_h = side - 2 * pad, side - 2 * pad

    font_size = side
    font = _load_font(font_size)
    tmp_draw = draw
    while True:
        if hasattr(tmp_draw, "textbbox"):
            l, t, r, b = tmp_draw.textbbox((0, 0), label, font=font)
            tw, th = r - l, b - t
        else:
            tw, th = tmp_draw.textsize(label, font=font)
        if (tw <= max_w and th <= max_h) or font_size <= 10:
            break
        font_size -= 2
        font = _load_font(font_size)

    # Центрирование anchor="mm" с фолбэком
    try:
        draw.text((cx, cy), label, font=font, fill="black", anchor="mm")
    except TypeError:
        if hasattr(draw, "textbbox"):
            l, t, r, b = draw.textbbox((0, 0), label, font=font)
            tw, th = r - l, b - t
        else:
            tw, th = draw.textsize(label, font=font)
        tx, ty = cx - tw // 2, cy - th // 2
        draw.text((tx, ty), label, font=font, fill="black")

    fname = f"box_{box_id}.png"
    img.save(os.path.join(QR_DIR, fname))
    return fname

def collect_files(req) -> list:
    """Собираем файлы из разных инпутов: поддерживаем и photos[] и photos (iOS капризничает)."""
    files = []
    for key in ("photos[]", "photos"):
        files.extend(req.files.getlist(key))
    return files

# ---------- роуты ----------
@app.route("/")
def index():
    return render_template("form.html")

@app.route("/add", methods=["POST"])
def add_box():
    ensure_dirs()
    name     = (request.form.get("box_name") or "").strip()
    contents = (request.form.get("contents") or "").strip() or None
    tags_raw = request.form.get("tags")

    if not name:
        flash("Укажите название коробки.", "danger")
        return redirect(url_for("index"))

    box = Box(name=name, contents=contents)
    db.session.add(box)
    set_box_tags(box, parse_tags(tags_raw))
    db.session.commit()  # получить id

    box.qr_filename = generate_qr_for_box(box.id)

    files = collect_files(request)
    print(f"[ADD] получено файлов: {len(files)}")
    saved = 0
    for f in files:
        if f and allowed_file(f.filename):
            fname = save_image(f)
            if fname:
                db.session.add(Photo(filename=fname, box=box))
                saved += 1

    db.session.commit()
    flash(f"Коробка добавлена. Фото: {saved}", "success")
    return redirect(url_for("view_box", box_id=box.id, show_qr=1))

@app.route("/boxes")
@app.route("/list")
def list_boxes():
    q = (request.args.get("q") or "").strip()
    t = (request.args.get("t") or "").strip().lower()
    query = Box.query

    if q:
        query = (
            query
            .outerjoin(box_tags, Box.id == box_tags.c.box_id)
            .outerjoin(Tag, Tag.id == box_tags.c.tag_id)
            .filter(or_(
                Box.name.ilike(f"%{q}%"),
                Box.contents.ilike(f"%{q}%"),
                Tag.name.ilike(f"%{q}%"),
            ))
            .distinct()
        )
    if t:
        query = (
            query
            .join(box_tags, Box.id == box_tags.c.box_id)
            .join(Tag, Tag.id == box_tags.c.tag_id)
            .filter(Tag.name == t)
        )

    boxes = query.order_by(Box.id.desc()).all()
    all_tags = Tag.query.order_by(Tag.name.asc()).limit(40).all()

    records = [{
        "id": b.id,
        "name": b.name,
        "url": url_for("view_box", box_id=b.id, _external=True),
        "qr_filename": b.qr_filename,
        "tags": [tg.name for tg in b.tags],
    } for b in boxes]

    return render_template("list.html", records=records, q=q, all_tags=all_tags, t=t)

@app.route("/box/<int:box_id>", methods=["GET", "POST"])
def view_box(box_id: int):
    ensure_dirs()
    box = Box.query.get_or_404(box_id)

    if request.method == "POST":
        contents = (request.form.get("contents") or "").strip()
        box.contents = contents if contents else None
        set_box_tags(box, parse_tags(request.form.get("tags")))

        files = collect_files(request)
        print(f"[EDIT] получено файлов: {len(files)}")
        added = 0
        for f in files:
            if f and allowed_file(f.filename):
                fname = save_image(f)
                if fname:
                    db.session.add(Photo(filename=fname, box=box))
                    added += 1

        db.session.commit()
        flash(f"Сохранено. Добавлено фото: {added}", "success")
        return redirect(url_for("view_box", box_id=box.id))

    show_qr = request.args.get("show_qr") == "1"
    return render_template("box.html", box=box, show_qr=show_qr)

@app.route("/photo/<int:photo_id>/delete", methods=["POST"])
def delete_photo(photo_id: int):
    photo  = Photo.query.get_or_404(photo_id)
    path   = os.path.join(UPLOAD_DIR, photo.filename)
    box_id = photo.box_id
    try:
        if os.path.exists(path):
            os.remove(path)
    finally:
        db.session.delete(photo)
        db.session.commit()
    flash("Фото удалено", "warning")
    return redirect(url_for("view_box", box_id=box_id))

# ------ ПЕЧАТЬ (крупные QR + разметка для вырезания) ------
@app.route("/print-all")
def print_all():
    boxes = Box.query.order_by(Box.id.asc()).all()
    # карточки с пунктирной рамкой и «ножницами»
    return render_template_string(
        """
        <!doctype html>
        <html lang="ru"><head>
          <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
          <title>Печать всех QR</title>
          <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css" rel="stylesheet">
          <style>
            @page { margin: 12mm; }
            @media print { .no-print { display:none !important } }
            body { background:#fff; }
            .sheet { display:grid; grid-template-columns: repeat(auto-fill, minmax(70mm, 1fr)); gap: 8mm; }
            .cut-card {
              position: relative; border: 1.5px dashed #999; border-radius: 10px;
              padding: 8mm 6mm; text-align:center; background:#fff;
            }
            .cut-card .scissors {
              position:absolute; top:-12px; left:8px; font-size:14px; color:#777; background:#fff; padding:0 4px;
            }
            .qr { width: 50mm; height:auto; }
            .name { font-weight:600; margin-top: 6px; }
            .meta { color:#777; font-size: 12px; }
          </style>
        </head><body>
          <div class="container py-3 no-print">
            <div class="d-flex justify-content-between align-items-center mb-3">
              <h4 class="mb-0">Печать QR-карточек</h4>
              <div class="d-flex gap-2">
                <a href="{{ url_for('list_boxes') }}" class="btn btn-outline-secondary">← Список</a>
                <a href="{{ url_for('regen_all_qr', next='print') }}" class="btn btn-outline-primary"
                   onclick="return confirm('Пересоздать QR для всех коробок?')">Пересоздать все QR</a>
                <button class="btn btn-primary" onclick="window.print()">Печать</button>
              </div>
            </div>
          </div>

          <div class="container">
            <div class="sheet">
              {% for b in boxes %}
              <div class="cut-card">
                <span class="scissors">✂</span>
                {% if b.qr_filename %}
                  <img src="{{ url_for('static', filename='qr/' + b.qr_filename) }}" class="qr" alt="QR" loading="lazy">
                {% else %}
                  <div class="text-muted">Нет QR</div>
                {% endif %}
                <div class="name">{{ b.name }}</div>
                <div class="meta">#{{ b.id }}</div>
              </div>
              {% else %}
              <div>Пока нет коробок.</div>
              {% endfor %}
            </div>
          </div>
        </body></html>
        """,
        boxes=boxes,
    )

# ---- перегенерация всех QR (с возвратом) ----
@app.route("/regen-all-qr")
def regen_all_qr():
    ensure_dirs()
    boxes = Box.query.order_by(Box.id.asc()).all()
    for b in boxes:
        b.qr_filename = generate_qr_for_box(b.id)
    db.session.commit()
    flash(f"QR обновлены: {len(boxes)}", "success")
    nxt = (request.args.get("next") or "").lower()
    if nxt == "list":
        return redirect(url_for("list_boxes"))
    if nxt == "print":
        return redirect(url_for("print_all"))
    return "OK"

@app.route("/init-db")
def init_db():
    ensure_dirs()
    db.create_all()
    return "OK"

# ---------- запуск ----------
if __name__ == "__main__":
    ensure_dirs()
    with app.app_context():
        db.create_all()
    app.run(host="0.0.0.0", port=5000, debug=True)
