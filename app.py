import os, sys, uuid, re
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))
from functools import wraps
from datetime import datetime
from flask import Flask, render_template, request, redirect, url_for, flash, session, jsonify, abort
from werkzeug.security import check_password_hash
from config import Config
from models import (
    COMPANY_INFO, PROJECT_SORT, init_db, get_db, next_id, now_str, generate_slug, allowed_file,
    save_imagekit_file, pop_imagekit_file_id, get_mongo_status, get_about_media,
    get_portfolio_value_summary, build_company_profile_data,
    format_project, format_service, format_client, get_project_counts,
    get_active_services, get_active_clients
)
from imagekit_storage import is_imagekit_configured, upload_to_imagekit, delete_from_imagekit

app = Flask(__name__)
app.config.from_object(Config)
init_db()

DEFAULT_PROJECT_IMAGE = "https://images.unsplash.com/photo-1541888946425-d0fbb1861593?auto=format&fit=crop&w=1200&q=80"
DEFAULT_SERVICE_IMAGE = "https://images.unsplash.com/photo-1541888946425-d0fbb1861593?auto=format&fit=crop&w=600&q=80"

def save_upload(f, url_subpath='projects'):
    if f and f.filename and allowed_file(f.filename):
        ext = f.filename.rsplit('.', 1)[1].lower()
        name = f"{uuid.uuid4().hex[:12]}_{int(datetime.now().timestamp())}.{ext}"
        raw_bytes = f.read()
        if not is_imagekit_configured():
            flash('ImageKit.io is not configured (set IMAGEKIT_PRIVATE_KEY in .env).', 'danger')
            return None
        try:
            res = upload_to_imagekit(raw_bytes, name, subfolder=url_subpath)
            save_imagekit_file(res['url'], res['file_id'])
            return res['url']
        except Exception as exc:
            flash(f'ImageKit upload failed: {exc}', 'danger')
            return None
    return None

def is_url_in_use(url):
    if not url:
        return False
    db = get_db()
    if db.projects.find_one({'cover_image': url}, {'_id': 1}):
        return True
    if db.project_images.find_one({'image_url': url}, {'_id': 1}):
        return True
    if db.services.find_one({'image_url': url}, {'_id': 1}):
        return True
    if db.clients.find_one({'logo_url': url}, {'_id': 1}):
        return True
    if db.site_settings.find_one({'$or': [{'about_image': url}, {'operatives_images': url}]}, {'_id': 1}):
        return True
    return False

def remove_file(url):
    if not url or is_url_in_use(url):
        return
    file_id = pop_imagekit_file_id(url)
    if file_id and is_imagekit_configured():
        try:
            delete_from_imagekit(file_id)
        except Exception:
            pass

def save_gallery_images(project_id, files, urls, title, start_idx=0):
    db = get_db()
    ts = now_str()
    for f in (files or []):
        if f and getattr(f, 'filename', None):
            path = save_upload(f, url_subpath='projects')
            if path:
                db.project_images.insert_one({
                    'id': next_id('project_images'),
                    'project_id': int(project_id),
                    'image_url': path,
                    'caption': f"{title} Photo",
                    'sort_order': start_idx,
                    'created_at': ts,
                })
                start_idx += 1
    for u in [u.strip() for u in (urls or '').splitlines() if u.strip()]:
        db.project_images.insert_one({
            'id': next_id('project_images'),
            'project_id': int(project_id),
            'image_url': u,
            'caption': f"{title} Photo",
            'sort_order': start_idx,
            'created_at': ts,
        })
        start_idx += 1

def _parse_int(val, default=0):
    try:
        return int(val or default)
    except (TypeError, ValueError):
        return default


def extract_project_form(req, current_cover=None):
    """Validate project fields first (avoiding orphan uploads), then extract and upload cover."""
    f = req.form
    fields = {
        'title': f.get('title', '').strip(),
        'status': f.get('status', 'Ongoing').strip() or 'Ongoing',
        'category': f.get('category', '').strip(),
        'location': f.get('location', '').strip(),
        'client_name': f.get('client_name', '').strip(),
        'start_date': f.get('start_date', '').strip(),
        'completion_date': f.get('completion_date', '').strip(),
        'contract_value': f.get('contract_value', '').strip(),
        'description': f.get('description', '').strip(),
        'sort_order': _parse_int(f.get('sort_order'), 0),
    }
    fields['summary'] = f.get('summary', '').strip() or fields['title']
    fields['scope_points'] = [s.strip().lstrip('-*•').strip() for s in f.get('scope_points', '').splitlines() if s.strip()]

    if not all(fields[k] for k in ('title', 'category', 'location', 'client_name', 'description')):
        return None

    uploaded_cover = save_upload(req.files.get('cover_image_file'), url_subpath='projects')
    url_cover = f.get('cover_image_url', '').strip()
    fields['cover_image'] = uploaded_cover or url_cover or current_cover or DEFAULT_PROJECT_IMAGE
    return fields


def extract_service_form(req, current_image=None):
    """Validate service fields first (avoiding orphan uploads), then extract and upload image."""
    f = req.form
    title = f.get('title', '').strip()
    description = f.get('description', '').strip()
    if not title or not description:
        return None

    uploaded_img = save_upload(req.files.get('cover_image_file'), url_subpath='services')
    url_img = f.get('cover_image_url', '').strip()
    return {
        'title': title,
        'description': description,
        'bullet_points': [b.strip().lstrip('-*•✓').strip() for b in f.get('bullet_points', '').splitlines() if b.strip()],
        'image_url': uploaded_img or url_img or current_image or DEFAULT_SERVICE_IMAGE,
        'icon_key': f.get('icon_key', 'concrete').strip() or 'concrete',
        'sort_order': _parse_int(f.get('sort_order'), 0),
        'is_active': 1 if f.get('is_active', '1') == '1' else 0,
    }


def extract_client_form(req):
    """Validate client fields first, then extract and upload optional company logo."""
    f = req.form
    name = f.get('name', '').strip()
    if not name:
        return None
    uploaded_logo = save_upload(req.files.get('cover_image_file'), url_subpath='clients')
    url_logo = f.get('cover_image_url', '').strip()
    return {
        'name': name,
        'subtitle': f.get('subtitle', '').strip(),
        'logo_url': uploaded_logo or url_logo,
        'sort_order': _parse_int(f.get('sort_order'), 0),
        'is_active': 1 if f.get('is_active', '1') == '1' else 0,
    }


def login_required(f):
    @wraps(f)
    def wrap(*args, **kwargs):
        if 'user_id' not in session:
            flash('Please log in to access the Admin Control Panel.', 'warning')
            return redirect(url_for('admin_login', next=request.url))
        return f(*args, **kwargs)
    return wrap


@app.context_processor
def inject_global_data():
    return {
        **COMPANY_INFO,
        'current_year': datetime.now().year,
        'current_user': session.get('user_name'),
        'is_logged_in': 'user_id' in session,
        'nav_services': get_active_services(),
    }

def _build_project_query(st, cat, q):
    filt = {}
    if st and st.lower() != 'all':
        filt['status'] = {'$regex': f'^{re.escape(st)}$', '$options': 'i'}
    if cat and cat.lower() != 'all':
        filt['category'] = cat
    if q:
        rx = {'$regex': re.escape(q), '$options': 'i'}
        filt['$or'] = [{'title': rx}, {'location': rx}, {'client_name': rx}, {'category': rx}]
    return filt

# ================= PUBLIC FRONTEND =================
@app.route('/')
def home():
    db = get_db()
    projects = [format_project(p) for p in db.projects.find({}, {'_id': 0}).sort(PROJECT_SORT)]
    services_list = get_active_services()
    tot, ong, comp = get_project_counts()
    portfolio = get_portfolio_value_summary(projects)
    return render_template('index.html', projects=projects, services=services_list,
                           clients=get_active_clients(),
                           about_media=get_about_media(),
                           total_projects=tot, ongoing_count=ong, completed_count=comp,
                           portfolio_value=portfolio['short_label'],
                           portfolio_exact=portfolio['exact_label'])

def _parse_profile_export_args(args):
    """Parse query options for the A4 company profile print view."""
    status = args.get('status', 'all').strip().lower()
    # Multi-value fallback for HTML checkbox + hidden 0 pair: last value wins
    def _flag(name, default=True):
        vals = args.getlist(name) if hasattr(args, 'getlist') else []
        raw = vals[-1] if vals else args.get(name)
        if raw is None:
            return default
        return str(raw).strip().lower() in ('1', 'true', 'yes', 'on')

    return {
        'status': status,
        'show_values': _flag('show_values', True),
        'include_gallery': _flag('include_gallery', True),
        'include_operatives': _flag('include_operatives', True),
    }


@app.route('/about')
def about():
    tot, _, comp = get_project_counts()
    return render_template('about.html', about_media=get_about_media(),
                           clients=get_active_clients(),
                           total_projects=tot, completed_count=comp)


@app.route('/company-profile')
def company_profile():
    opts = _parse_profile_export_args(request.args)
    profile = build_company_profile_data(**opts)
    return render_template('company_profile.html', profile=profile)

@app.route('/services')
def services():
    return render_template('services.html', services=get_active_services())

@app.route('/projects')
def projects():
    db = get_db()
    st = request.args.get('status', 'all').strip()
    cat = request.args.get('category', 'all').strip()
    q = request.args.get('q', '').strip()
    filt = _build_project_query(st, cat, q)
    items = [format_project(p) for p in db.projects.find(filt, {'_id': 0}).sort(PROJECT_SORT)]
    categories = sorted([c for c in db.projects.distinct('category') if c])
    tot, ong, comp = get_project_counts()
    return render_template('projects.html', projects=items, categories=categories, active_status=st,
                           active_category=cat, search_query=q, total_count=tot, ongoing_count=ong, completed_count=comp)

@app.route('/projects/<path:slug_or_id>')
def project_detail(slug_or_id):
    db = get_db()
    row = db.projects.find_one({'id': int(slug_or_id)}, {'_id': 0}) if slug_or_id.isdigit() else None
    if not row:
        row = db.projects.find_one({'slug': slug_or_id}, {'_id': 0})
    if not row:
        abort(404)
    p = format_project(row)
    gallery = list(db.project_images.find({'project_id': p['id']}, {'_id': 0}).sort([('sort_order', 1), ('id', 1)]))
    related = [format_project(r) for r in db.projects.find(
        {'id': {'$ne': p['id']}, '$or': [{'category': p['category']}, {'status': p['status']}]},
        {'_id': 0}
    ).limit(3)]
    return render_template('project_detail.html', project=p, gallery=gallery, related=related)

@app.route('/contact', methods=['GET', 'POST'])
def contact():
    if request.method == 'POST':
        f = request.form
        name, email, msg = f.get('name', '').strip(), f.get('email', '').strip(), f.get('message', '').strip()
        if not name or not email or not msg:
            flash('Please provide your name, email address, and project requirements.', 'danger')
            return redirect(url_for('contact'))
        db = get_db()
        db.inquiries.insert_one({
            'id': next_id('inquiries'),
            'name': name,
            'email': email,
            'phone': f.get('phone', '').strip(),
            'service': f.get('service', '').strip(),
            'subject': f.get('subject', '').strip() or f"Inquiry from {name}",
            'message': msg,
            'status': 'New',
            'created_at': now_str(),
        })
        flash('Thank you for contacting MOHAMMAD CONSTRUCTION & ENGINEERING. Our civil engineering team will respond within 24 hours.', 'success')
        return redirect(url_for('contact'))
    return render_template('contact.html', services=get_active_services())

# ================= PUBLIC API =================
@app.route('/api/services')
def api_services():
    items = get_active_services()
    return jsonify({'success': True, 'count': len(items), 'services': items})


@app.route('/api/clients')
def api_clients():
    items = get_active_clients()
    return jsonify({'success': True, 'count': len(items), 'clients': items})

@app.route('/api/projects')
def api_projects():
    db = get_db()
    st = request.args.get('status', 'all').strip()
    cat = request.args.get('category', 'all').strip()
    q = request.args.get('q', '').strip()
    filt = _build_project_query(st, cat, q)
    results = [format_project(r) for r in db.projects.find(filt, {'_id': 0}).sort(PROJECT_SORT)]
    return jsonify({'success': True, 'count': len(results), 'projects': results})

@app.route('/api/projects/<int:project_id>')
def api_project_detail(project_id):
    db = get_db()
    row = db.projects.find_one({'id': project_id}, {'_id': 0})
    if not row:
        return jsonify({'success': False, 'message': 'Project not found'}), 404
    p = format_project(row)
    p['gallery'] = list(db.project_images.find({'project_id': project_id}, {'_id': 0}).sort([('sort_order', 1), ('id', 1)]))
    return jsonify({'success': True, 'project': p})

@app.route('/api/inquiry', methods=['POST'])
def api_inquiry():
    d = request.get_json(silent=True) or request.form
    name, email, msg = d.get('name', '').strip(), d.get('email', '').strip(), d.get('message', '').strip()
    if not name or not email or not msg:
        return jsonify({'success': False, 'message': 'Please fill out name, email, and project scope.'}), 400
    db = get_db()
    db.inquiries.insert_one({
        'id': next_id('inquiries'),
        'name': name,
        'email': email,
        'phone': d.get('phone', '').strip(),
        'service': d.get('service', '').strip(),
        'subject': d.get('subject', 'Quote Request').strip(),
        'message': msg,
        'status': 'New',
        'created_at': now_str(),
    })
    return jsonify({'success': True, 'message': 'Thank you! Your inquiry has been forwarded to our engineering project directors.'})

# ================= ADMIN CONTROL PANEL =================
@app.route('/admin/login', methods=['GET', 'POST'])
def admin_login():
    if 'user_id' in session:
        return redirect(url_for('admin_dashboard'))
    if request.method == 'POST':
        login = request.form.get('username', '').strip()
        pw = request.form.get('password', '').strip()
        db = get_db()
        rx = {'$regex': f'^{re.escape(login)}$', '$options': 'i'}
        user = db.users.find_one({'$or': [{'username': rx}, {'email': rx}]}, {'_id': 0})
        if user and check_password_hash(user['password_hash'], pw):
            session.update({'user_id': user['id'], 'user_name': user['full_name'], 'username': user['username'], 'user_role': user['role']})
            flash(f"Welcome back, {user['full_name']}! You have logged into the Admin Management Portal.", 'success')
            return redirect(request.args.get('next') or url_for('admin_dashboard'))
        flash('Invalid username/email or password. Please verify your credentials.', 'danger')
    return render_template('admin/login.html')

@app.route('/admin/logout')
def admin_logout():
    session.clear()
    flash('You have been logged out of the Admin Control Panel.', 'info')
    return redirect(url_for('admin_login'))

@app.route('/admin')
@app.route('/admin/dashboard')
@login_required
def admin_dashboard():
    db = get_db()
    tot, ong, comp = get_project_counts()
    svc_tot = db.services.count_documents({})
    svc_act = db.services.count_documents({'is_active': 1})
    cl_tot = db.clients.count_documents({})
    inq_tot = db.inquiries.count_documents({})
    inq_new = db.inquiries.count_documents({'status': 'New'})
    img_tot = db.project_images.count_documents({})
    ik_tot = db.imagekit_files.count_documents({})
    rec_p = [format_project(p) for p in db.projects.find({}, {'_id': 0}).sort('id', -1).limit(5)]
    rec_i = list(db.inquiries.find({}, {'_id': 0}).sort('id', -1).limit(5))
    return render_template('admin/dashboard.html', total_projects=tot, ongoing_count=ong, completed_count=comp,
                           total_services=svc_tot, active_services=svc_act, total_clients=cl_tot,
                           inquiries_count=inq_tot, unread_inquiries=inq_new, total_images=img_tot,
                           imagekit_configured=is_imagekit_configured(), imagekit_count=ik_tot,
                           mongo_status=get_mongo_status(),
                           recent_projects=rec_p, recent_inquiries=rec_i)

@app.route('/admin/projects')
@login_required
def admin_projects_list():
    db = get_db()
    st, q = request.args.get('status', 'all').strip(), request.args.get('q', '').strip()
    filt = _build_project_query(st, 'all', q)
    projs = [format_project(p) for p in db.projects.find(filt, {'_id': 0}).sort(PROJECT_SORT)]
    counts = {
        doc['_id']: doc['cnt']
        for doc in db.project_images.aggregate([{'$group': {'_id': '$project_id', 'cnt': {'$sum': 1}}}])
    }
    for p in projs:
        p['gallery_count'] = counts.get(p['id'], 0)
    return render_template('admin/projects_list.html', projects=projs, current_status=st, search_query=q)

@app.route('/admin/projects/new', methods=['GET', 'POST'])
@login_required
def admin_project_new():
    db = get_db()
    if request.method == 'POST':
        data = extract_project_form(request)
        if not data:
            flash('Please fill in all required fields (Project Name, Category, Location, Client Name, and Description).', 'danger')
            return render_template('admin/project_form.html', action='new', project=request.form)
        pid = next_id('projects')
        ts = now_str()
        data.update({
            'id': pid,
            'slug': generate_slug(data['title'], table='projects'),
            'featured': 1,
            'created_at': ts,
            'updated_at': ts,
        })
        db.projects.insert_one(data)
        save_gallery_images(pid, request.files.getlist('gallery_files'), request.form.get('gallery_urls'), data['title'])
        flash(f'Project "{data["title"]}" successfully created and published to the portal.', 'success')
        return redirect(url_for('admin_projects_list'))
    top = db.projects.find_one({}, {'sort_order': 1}, sort=[('sort_order', -1)])
    next_order = (int(top['sort_order']) if top and top.get('sort_order') is not None else 0) + 1
    return render_template('admin/project_form.html', action='new', project={'sort_order': next_order})

@app.route('/admin/projects/<int:project_id>/edit', methods=['GET', 'POST'])
@login_required
def admin_project_edit(project_id):
    db = get_db()
    p = db.projects.find_one({'id': project_id}, {'_id': 0})
    if not p:
        flash('Project not found.', 'danger')
        return redirect(url_for('admin_projects_list'))
    p_dict = format_project(p)
    p_dict['scope_points_raw'] = '\n'.join(p_dict.get('scope_points') or [])
    gallery = list(db.project_images.find({'project_id': project_id}, {'_id': 0}).sort([('sort_order', 1), ('id', 1)]))

    if request.method == 'POST':
        data = extract_project_form(request, current_cover=p['cover_image'])
        if not data:
            flash('Please fill in all required fields.', 'danger')
            return render_template('admin/project_form.html', action='edit', project=p_dict, gallery=gallery)
        old_cover = p['cover_image']
        data['slug'] = generate_slug(data['title'], project_id=project_id, table='projects')
        data['updated_at'] = now_str()
        db.projects.update_one({'id': project_id}, {'$set': data})
        if data['cover_image'] != old_cover:
            remove_file(old_cover)
        save_gallery_images(project_id, request.files.getlist('gallery_files'), request.form.get('gallery_urls'), data['title'], start_idx=len(gallery))
        flash(f'Project "{data["title"]}" updated successfully.', 'success')
        return redirect(url_for('admin_projects_list'))
    return render_template('admin/project_form.html', action='edit', project=p_dict, gallery=gallery)

@app.route('/admin/projects/<int:project_id>/delete', methods=['GET', 'POST'])
@login_required
def admin_project_delete(project_id):
    db = get_db()
    p = db.projects.find_one({'id': project_id}, {'_id': 0})
    if not p:
        flash('Project not found.', 'danger')
        return redirect(url_for('admin_projects_list'))
    if request.method == 'POST':
        gallery_urls = [img['image_url'] for img in db.project_images.find({'project_id': project_id}, {'image_url': 1})]
        db.project_images.delete_many({'project_id': project_id})
        db.projects.delete_one({'id': project_id})
        for url in gallery_urls:
            remove_file(url)
        remove_file(p['cover_image'])
        flash(f'Project "{p["title"]}" and its associated media have been removed.', 'success')
        return redirect(url_for('admin_projects_list'))
    return render_template('admin/project_delete.html', project=format_project(p))

@app.route('/admin/projects/<int:project_id>/toggle-status', methods=['POST'])
@login_required
def admin_toggle_status(project_id):
    db = get_db()
    row = db.projects.find_one({'id': project_id}, {'status': 1})
    if row:
        new_st = 'Completed' if row['status'] == 'Ongoing' else 'Ongoing'
        db.projects.update_one({'id': project_id}, {'$set': {'status': new_st, 'updated_at': now_str()}})
        flash(f"Project status switched to {new_st}.", 'success')
    return redirect(request.referrer or url_for('admin_projects_list'))

@app.route('/admin/project-images/<int:image_id>/delete', methods=['POST'])
@login_required
def admin_delete_gallery_image(image_id):
    db = get_db()
    img = db.project_images.find_one({'id': image_id}, {'_id': 0})
    if img:
        db.project_images.delete_one({'id': image_id})
        remove_file(img['image_url'])
        return jsonify({'success': True, 'message': 'Photo removed.'})
    return jsonify({'success': False, 'message': 'Image not found.'}), 404

# ================= ADMIN SERVICES CRUD =================
@app.route('/admin/services')
@login_required
def admin_services_list():
    db = get_db()
    st, q = request.args.get('status', 'all'), request.args.get('q', '').strip()
    filt = {}
    if st == 'active':
        filt['is_active'] = 1
    elif st == 'hidden':
        filt['is_active'] = 0
    if q:
        rx = {'$regex': re.escape(q), '$options': 'i'}
        filt['$or'] = [{'title': rx}, {'description': rx}]
    items = [format_service(s) for s in db.services.find(filt, {'_id': 0}).sort([('sort_order', 1), ('id', 1)])]
    return render_template('admin/services_list.html', services=items, current_status=st, search_query=q)

@app.route('/admin/services/new', methods=['GET', 'POST'])
@login_required
def admin_service_new():
    db = get_db()
    if request.method == 'POST':
        data = extract_service_form(request)
        if not data:
            flash('Please fill in Service Title and Description.', 'danger')
            return render_template('admin/service_form.html', action='new', service=request.form)
        ts = now_str()
        data.update({
            'id': next_id('services'),
            'slug': generate_slug(data['title'], table='services'),
            'created_at': ts,
            'updated_at': ts,
        })
        db.services.insert_one(data)
        flash(f'Service "{data["title"]}" created and published.', 'success')
        return redirect(url_for('admin_services_list'))
    top = db.services.find_one({}, {'sort_order': 1}, sort=[('sort_order', -1)])
    next_order = (int(top['sort_order']) if top and top.get('sort_order') is not None else 0) + 1
    return render_template('admin/service_form.html', action='new', service={'sort_order': next_order, 'is_active': 1, 'icon_key': 'concrete'})

@app.route('/admin/services/<int:service_id>/edit', methods=['GET', 'POST'])
@login_required
def admin_service_edit(service_id):
    db = get_db()
    row = db.services.find_one({'id': service_id}, {'_id': 0})
    if not row:
        flash('Service not found.', 'danger')
        return redirect(url_for('admin_services_list'))
    svc = format_service(row)
    svc['bullet_points_raw'] = '\n'.join(svc.get('bullet_points') or [])

    if request.method == 'POST':
        data = extract_service_form(request, current_image=row.get('image_url'))
        if not data:
            flash('Please fill in Service Title and Description.', 'danger')
            return render_template('admin/service_form.html', action='edit', service=svc)
        old_image = row.get('image_url')
        data['slug'] = generate_slug(data['title'], project_id=service_id, table='services')
        data['updated_at'] = now_str()
        db.services.update_one({'id': service_id}, {'$set': data})
        if data['image_url'] != old_image and old_image:
            remove_file(old_image)
        flash(f'Service "{data["title"]}" updated successfully.', 'success')
        return redirect(url_for('admin_services_list'))
    return render_template('admin/service_form.html', action='edit', service=svc)

@app.route('/admin/services/<int:service_id>/delete', methods=['GET', 'POST'])
@login_required
def admin_service_delete(service_id):
    db = get_db()
    row = db.services.find_one({'id': service_id}, {'_id': 0})
    if not row:
        flash('Service not found.', 'danger')
        return redirect(url_for('admin_services_list'))
    if request.method == 'POST':
        db.services.delete_one({'id': service_id})
        if row['image_url']:
            remove_file(row['image_url'])
        flash(f'Service "{row["title"]}" has been removed.', 'success')
        return redirect(url_for('admin_services_list'))
    return render_template('admin/service_delete.html', service=format_service(row))

@app.route('/admin/services/<int:service_id>/toggle-active', methods=['POST'])
@login_required
def admin_service_toggle_active(service_id):
    db = get_db()
    row = db.services.find_one({'id': service_id}, {'is_active': 1})
    if row:
        new_val = 0 if row['is_active'] else 1
        db.services.update_one({'id': service_id}, {'$set': {'is_active': new_val, 'updated_at': now_str()}})
        flash(f"Service visibility switched to {'Active' if new_val else 'Hidden'}.", 'success')
    return redirect(request.referrer or url_for('admin_services_list'))

# ================= ADMIN CLIENTS CRUD =================
@app.route('/admin/clients')
@login_required
def admin_clients_list():
    db = get_db()
    st, q = request.args.get('status', 'all'), request.args.get('q', '').strip()
    filt = {}
    if st == 'active':
        filt['is_active'] = 1
    elif st == 'hidden':
        filt['is_active'] = 0
    if q:
        rx = {'$regex': re.escape(q), '$options': 'i'}
        filt['$or'] = [{'name': rx}, {'subtitle': rx}]
    items = [format_client(c) for c in db.clients.find(filt, {'_id': 0}).sort([('sort_order', 1), ('id', 1)])]
    return render_template('admin/clients_list.html', clients=items, current_status=st, search_query=q)

@app.route('/admin/clients/new', methods=['GET', 'POST'])
@login_required
def admin_client_new():
    db = get_db()
    if request.method == 'POST':
        data = extract_client_form(request)
        if not data:
            flash('Please enter the Client Company Name.', 'danger')
            return render_template('admin/client_form.html', action='new', client=request.form)
        ts = now_str()
        data.update({'id': next_id('clients'), 'created_at': ts, 'updated_at': ts})
        db.clients.insert_one(data)
        flash(f'Client "{data["name"]}" added.', 'success')
        return redirect(url_for('admin_clients_list'))
    top = db.clients.find_one({}, {'sort_order': 1}, sort=[('sort_order', -1)])
    next_order = (int(top['sort_order']) if top and top.get('sort_order') is not None else 0) + 1
    return render_template('admin/client_form.html', action='new', client={'sort_order': next_order, 'is_active': 1})

@app.route('/admin/clients/<int:client_id>/edit', methods=['GET', 'POST'])
@login_required
def admin_client_edit(client_id):
    db = get_db()
    row = db.clients.find_one({'id': client_id}, {'_id': 0})
    if not row:
        flash('Client not found.', 'danger')
        return redirect(url_for('admin_clients_list'))
    client_obj = format_client(row)
    if request.method == 'POST':
        data = extract_client_form(request)
        if not data:
            flash('Please enter the Client Company Name.', 'danger')
            return render_template('admin/client_form.html', action='edit', client=client_obj)
        old_logo = row.get('logo_url')
        data['updated_at'] = now_str()
        db.clients.update_one({'id': client_id}, {'$set': data})
        if old_logo and data['logo_url'] != old_logo:
            remove_file(old_logo)
        flash(f'Client "{data["name"]}" updated.', 'success')
        return redirect(url_for('admin_clients_list'))
    return render_template('admin/client_form.html', action='edit', client=client_obj)

@app.route('/admin/clients/<int:client_id>/delete', methods=['POST'])
@login_required
def admin_client_delete(client_id):
    db = get_db()
    row = db.clients.find_one({'id': client_id}, {'_id': 0})
    if row:
        db.clients.delete_one({'id': client_id})
        if row.get('logo_url'):
            remove_file(row['logo_url'])
        flash(f'Client "{row["name"]}" removed.', 'success')
    return redirect(request.referrer or url_for('admin_clients_list'))

@app.route('/admin/clients/<int:client_id>/toggle-active', methods=['POST'])
@login_required
def admin_client_toggle_active(client_id):
    db = get_db()
    row = db.clients.find_one({'id': client_id}, {'is_active': 1})
    if row:
        new_val = 0 if row['is_active'] else 1
        db.clients.update_one({'id': client_id}, {'$set': {'is_active': new_val, 'updated_at': now_str()}})
        flash(f"Client visibility switched to {'Active' if new_val else 'Hidden'}.", 'success')
    return redirect(request.referrer or url_for('admin_clients_list'))

# ================= ADMIN ABOUT US MEDIA =================
@app.route('/admin/about-media', methods=['GET', 'POST'])
@login_required
def admin_about_media():
    current = get_about_media()
    if request.method == 'POST':
        f = request.form
        uploaded_main = save_upload(request.files.get('cover_image_file'), url_subpath='about')
        url_main = f.get('cover_image_url', '').strip()
        new_about_img = uploaded_main or (url_main if url_main else current['about_image'])

        new_ops = []
        for idx in range(1, 5):
            cur_op = current['operatives_images'][idx - 1]
            up_op = save_upload(request.files.get(f'operatives_file_{idx}'), url_subpath='about')
            url_op = f.get(f'operatives_url_{idx}', '').strip()
            new_ops.append(up_op or (url_op if url_op else cur_op))

        db = get_db()
        db.site_settings.update_one(
            {'_id': 'about_media'},
            {'$set': {
                'about_image': new_about_img,
                'operatives_images': new_ops,
                'updated_at': now_str(),
            }},
            upsert=True,
        )

        # Clean up replaced ImageKit uploads if no longer used anywhere else
        if new_about_img != current['about_image']:
            remove_file(current['about_image'])
        for old_op, new_op in zip(current['operatives_images'], new_ops):
            if new_op != old_op:
                remove_file(old_op)

        flash('About Us photos updated successfully.', 'success')
        return redirect(url_for('admin_about_media'))
    return render_template('admin/about_media.html', media=current)

@app.route('/admin/inquiries')
@login_required
def admin_inquiries():
    db = get_db()
    items = list(db.inquiries.find({}, {'_id': 0}).sort('id', -1))
    return render_template('admin/inquiries.html', inquiries=items)

@app.route('/admin/inquiries/<int:inquiry_id>/status', methods=['POST'])
@login_required
def admin_inquiry_update_status(inquiry_id):
    db = get_db()
    db.inquiries.update_one({'id': inquiry_id}, {'$set': {'status': request.form.get('status', 'Replied')}})
    flash('Inquiry status updated.', 'success')
    return redirect(url_for('admin_inquiries'))

@app.route('/admin/inquiries/<int:inquiry_id>/delete', methods=['POST'])
@login_required
def admin_inquiry_delete(inquiry_id):
    db = get_db()
    db.inquiries.delete_one({'id': inquiry_id})
    flash('Inquiry removed.', 'success')
    return redirect(url_for('admin_inquiries'))

@app.errorhandler(404)
def page_not_found(e): return render_template('404.html'), 404

@app.errorhandler(500)
def internal_server_error(e): return render_template('500.html'), 500

if __name__ == '__main__':
    app.run(host=Config.HOST, port=Config.PORT, debug=Config.DEBUG)
