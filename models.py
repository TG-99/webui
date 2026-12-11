import json, math, re
from datetime import datetime, timezone
from pymongo import MongoClient, ReturnDocument, ASCENDING
from werkzeug.security import generate_password_hash
from config import Config

COMPANY_INFO = {
    'company_name': 'MOHAMMAD CONSTRUCTION & ENGINEERING SDN. BHD.',
    'company_reg': '202301026815 (1520738-A)',
    'cidb_reg': '0120241226-WP148385',
    'cidb_grade': 'CIDB Grade G5 (B04, CE21, M15)',
    'phone_primary': '+60 11-2100 2014',
    'phone_office': '+60 3-2202 7071',
    'phone_mobile': '+60 11-2100 2014',
    'email_primary': 'mohammadconstruction3@gmail.com',
    'email_tenders': 'mohammadconstruction3@gmail.com',
    'office_address': 'No.55-2 -Jalan Tasik Utama 4, Medan Niaga Tasik Damai Sungai Besi, 57000, Kuala Lumpur Wp, Malaysia',
    'operating_hours': 'Mon - Sun: 8:00 AM - 8:00 PM',
}

DEFAULT_SERVICES = [
    {
        'title': 'Reinforced Concrete (RC) Works',
        'slug': 'reinforced-concrete-rc-works',
        'description': 'Full-scope substructure and superstructure RC works for residential developments and industrial treatment plants, from pile caps and ground beams to columns, slabs, and concrete casting.',
        'bullet_points': [
            'Pile cap, ground beam & slab formwork',
            'High-tensile steel bar bending & fixing',
            'Water & waste treatment plant RC structures',
        ],
        'image_url': 'https://ik.imagekit.io/mcel/mcel/projects/gemas_rc_2_393nFa2_cU.jpg',
        'icon_key': 'concrete',
        'sort_order': 1,
    },
    {
        'title': 'Structural Steel Fabrication',
        'slug': 'structural-steel-fabrication',
        'description': 'Precision structural steel fabrication and erection engineered to exacting quality standards for industrial facilities, commercial superstructures, and custom steel assemblies.',
        'bullet_points': [
            'Custom structural steel trusses & frames',
            'Precision fabrication & site erection',
            'Industrial & building structural components',
        ],
        'image_url': 'https://ik.imagekit.io/mcel/mcel/projects/gemas_rc_1_IIOJR2AVvC.jpg',
        'icon_key': 'steel',
        'sort_order': 2,
    },
    {
        'title': 'Suction Tanks & Elevated Water Tanks (EWT)',
        'slug': 'suction-tanks-and-elevated-water-tanks-ewt',
        'description': 'Specialized civil construction of circular reinforced concrete suction tanks and multi-tier elevated water tanks (EWT) complete with heavy shoring, scaffolding, and water-retaining concrete decks.',
        'bullet_points': [
            'Circular RC suction tank base & wall rebar',
            'Multi-level shoring, scaffolding & elevated decks',
            'Water-retaining concrete structural execution',
        ],
        'image_url': 'https://ik.imagekit.io/mcel/mcel/projects/gemas_ewt_3_YuYiSfRg9S.jpg',
        'icon_key': 'water',
        'sort_order': 3,
    },
    {
        'title': 'Drainage & HDPE Pipe Systems',
        'slug': 'drainage-and-hdpe-pipe-systems',
        'description': 'Cast-in-situ concrete drainage channels (longkang) and high-density polyethylene (HDPE) underground piping systems engineered for residential developments and high-tech manufacturing campuses.',
        'bullet_points': [
            'Trench excavation, bedding & plate compaction',
            'Concrete monsoon drains & perimeter culverts',
            'HDPE pipe jointing, laying & system testing',
        ],
        'image_url': 'https://ik.imagekit.io/mcel/mcel/projects/gemas_drainage_3_rIe14djYIG.jpg',
        'icon_key': 'piping',
        'sort_order': 4,
    },
    {
        'title': 'Skim Coating, Finishing & Renovations',
        'slug': 'skim-coating-finishing-and-renovations',
        'description': 'Supply and application of architectural skim coat finishing for residential and manufacturing facilities, along with tiling, painting, demolition, and full turnkey commercial & hospitality renovations.',
        'bullet_points': [
            'Supply & apply skim coat for residential & factories',
            'Turnkey restaurant & commercial renovations',
            'Tiling, painting & interior refurbishment',
        ],
        'image_url': 'https://images.unsplash.com/photo-1513694203232-719a280e022f?auto=format&fit=crop&w=600&q=80',
        'icon_key': 'finishing',
        'sort_order': 5,
    },
    {
        'title': 'External & Landscaping Works',
        'slug': 'external-and-landscaping-works',
        'description': 'Comprehensive external civil finishes, site grading, hardscaping, perimeter works, and industrial campus landscaping packages for major semiconductor and industrial plants.',
        'bullet_points': [
            'Factory campus external civil finishes',
            'Hardscaping, walkways & perimeter works',
            'Industrial softscaping & site beautification',
        ],
        'image_url': 'https://images.unsplash.com/photo-1504307651254-35680f356dfd?auto=format&fit=crop&w=600&q=80',
        'icon_key': 'landscaping',
        'sort_order': 6,
    },
]

DEFAULT_CLIENTS = [
    {'name': 'LSH', 'subtitle': 'Property Developer', 'sort_order': 1},
    {'name': 'Besteel Engtech Sdn Bhd', 'subtitle': 'Main Contractor', 'sort_order': 2},
    {'name': 'Exyte Malaysia Sdn Bhd', 'subtitle': 'High-Tech Facility EPCM', 'sort_order': 3},
    {'name': 'JSNT2 Sdn Bhd', 'subtitle': 'Main Contractor', 'sort_order': 4},
    {'name': 'Kide International Sdn Bhd', 'subtitle': 'Main Contractor', 'sort_order': 5},
    {'name': 'ND Paper Malaysia (Selangor) Sdn Bhd', 'subtitle': 'Industrial Client', 'sort_order': 6},
    {'name': 'China Construction Third Engineering (M) Sdn Bhd', 'subtitle': 'Main Contractor', 'sort_order': 7},
    {'name': 'Ferrotec Manufacturing Malaysia Sdn Bhd', 'subtitle': 'Industrial Client', 'sort_order': 8},
    {'name': 'Suzhou Construction Engineering Group (M) Sdn Bhd', 'subtitle': 'Main Contractor', 'sort_order': 9},
    {'name': 'MaTiC Kuala Lumpur', 'subtitle': 'Venue & Hospitality', 'sort_order': 10},
]

DEFAULT_ABOUT_MEDIA = {
    '_id': 'about_media',
    'about_image': 'https://ik.imagekit.io/mcel/mcel/projects/gemas_ewt_1_fC7BrL5qdU.jpg',
    'operatives_images': [
        '/static/images/operatives_team_1.jpg',
        '/static/images/operatives_team_2.jpg',
        '/static/images/operatives_team_3.jpg',
        '/static/images/operatives_team_4.jpg',
    ],
}

_mongo_client = None


def get_mongo_client():
    """Return a cached PyMongo client connected to Config.MONGODB_URI."""
    global _mongo_client
    if _mongo_client is None:
        if not Config.MONGODB_URI:
            raise RuntimeError('MONGODB_URI is not configured in .env or environment variables.')
        _mongo_client = MongoClient(
            Config.MONGODB_URI,
            serverSelectionTimeoutMS=8000,
            connectTimeoutMS=8000,
        )
    return _mongo_client


def get_db():
    """Return the active MongoDB database handle."""
    return get_mongo_client()[Config.MONGODB_DB_NAME]


def now_str():
    return datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')


def next_id(collection_name):
    """Atomically increment and return an integer ID for the given collection."""
    db = get_db()
    doc = db.counters.find_one_and_update(
        {'_id': collection_name},
        {'$inc': {'seq': 1}},
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    return int(doc['seq'])


def init_db():
    """Ensure MongoDB indexes and seed default admin user/services on an empty database."""
    db = get_db()
    db.users.create_index([('id', ASCENDING)], unique=True)
    db.users.create_index([('username', ASCENDING)], unique=True)
    db.users.create_index([('email', ASCENDING)], unique=True)
    db.projects.create_index([('id', ASCENDING)], unique=True)
    db.projects.create_index([('slug', ASCENDING)], unique=True)
    db.project_images.create_index([('id', ASCENDING)], unique=True)
    db.project_images.create_index([('project_id', ASCENDING)])
    db.services.create_index([('id', ASCENDING)], unique=True)
    db.services.create_index([('slug', ASCENDING)], unique=True)
    db.inquiries.create_index([('id', ASCENDING)], unique=True)
    db.clients.create_index([('id', ASCENDING)], unique=True)
    db.imagekit_files.create_index([('url', ASCENDING)], unique=True)

    if db.users.count_documents({}) == 0:
        db.users.insert_one({
            'id': next_id('users'),
            'username': 'admin',
            'email': 'admin@mohammad-construction.com',
            'password_hash': generate_password_hash('admin123'),
            'full_name': 'Baharudin bin Maidin',
            'role': 'admin',
            'created_at': now_str(),
        })

    if db.services.count_documents({}) == 0:
        ts = now_str()
        for svc in DEFAULT_SERVICES:
            db.services.insert_one({
                'id': next_id('services'),
                'title': svc['title'],
                'slug': svc['slug'],
                'description': svc['description'],
                'bullet_points': svc['bullet_points'],
                'image_url': svc['image_url'],
                'icon_key': svc['icon_key'],
                'sort_order': svc['sort_order'],
                'is_active': 1,
                'created_at': ts,
                'updated_at': ts,
            })

    if db.clients.count_documents({}) == 0:
        ts = now_str()
        for cl in DEFAULT_CLIENTS:
            db.clients.insert_one({
                'id': next_id('clients'),
                'name': cl['name'],
                'subtitle': cl['subtitle'],
                'logo_url': '',
                'sort_order': cl['sort_order'],
                'is_active': 1,
                'created_at': ts,
                'updated_at': ts,
            })

    if not db.site_settings.find_one({'_id': 'about_media'}):
        db.site_settings.insert_one({
            '_id': 'about_media',
            'about_image': DEFAULT_ABOUT_MEDIA['about_image'],
            'operatives_images': list(DEFAULT_ABOUT_MEDIA['operatives_images']),
            'updated_at': now_str(),
        })

    if db.projects.count_documents({'sort_order': {'$exists': False}}) > 0:
        top = db.projects.find_one({'sort_order': {'$exists': True}}, {'sort_order': 1}, sort=[('sort_order', -1)])
        next_order = (int(top['sort_order']) if top and top.get('sort_order') is not None else 0) + 1
        for p in db.projects.find({'sort_order': {'$exists': False}}, {'_id': 1}).sort([('status', -1), ('id', -1)]):
            db.projects.update_one({'_id': p['_id']}, {'$set': {'sort_order': next_order}})
            next_order += 1


def generate_slug(title, project_id=None, table='projects'):
    assert table in ('projects', 'services')
    base = re.sub(r'[\s_-]+', '-', re.sub(r'[^a-zA-Z0-9\s-]', '', title.lower()).strip()) or 'item'
    slug, counter = base, 1
    db = get_db()
    col = db[table]
    while True:
        q = {'slug': slug}
        if project_id is not None:
            q['id'] = {'$ne': int(project_id)}
        if not col.find_one(q, {'_id': 1}):
            break
        slug = f"{base}-{counter}"
        counter += 1
    return slug


def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in Config.ALLOWED_EXTENSIONS


def save_imagekit_file(url, file_id):
    """Persist an ImageKit URL -> fileId mapping in MongoDB."""
    if not url or not file_id:
        return
    db = get_db()
    db.imagekit_files.update_one(
        {'url': url},
        {'$set': {'url': url, 'file_id': file_id, 'created_at': now_str()}},
        upsert=True,
    )


def pop_imagekit_file_id(url):
    """Look up and remove the ImageKit fileId mapping for a URL."""
    if not url:
        return None
    db = get_db()
    doc = db.imagekit_files.find_one_and_delete({'url': url})
    return doc['file_id'] if doc else None


def get_mongo_status():
    """Return live MongoDB Atlas connection and collection counts for Admin Dashboard."""
    if not Config.MONGODB_URI:
        return {'configured': False, 'connected': False}
    try:
        db = get_db()
        db.command('ping')
        return {
            'configured': True,
            'connected': True,
            'db_name': Config.MONGODB_DB_NAME,
        }
    except Exception as exc:
        return {'configured': True, 'connected': False, 'error': str(exc)}


def parse_contract_value(raw):
    """Parse a project's contract_value string into a numeric MYR amount; skip unit rates and pending items."""
    if not raw:
        return 0.0
    text = str(raw).strip()
    low = text.lower()
    if any(tok in low for tok in ('per block', 'per floor', 'per unit', '/block', '/floor', 'pending', 'confidential', 'n/a')):
        return 0.0
    m = re.search(r'(\d[\d,]*(?:\.\d+)?)\s*([mk])?\b', low)
    if not m:
        return 0.0
    num = float(m.group(1).replace(',', ''))
    suffix = m.group(2)
    if suffix == 'm':
        num *= 1_000_000.0
    elif suffix == 'k':
        num *= 1_000.0
    return num


def get_portfolio_value_summary(projects=None):
    """Sum contract values across all projects and return short and exact formatted RM labels."""
    if projects is None:
        projects = list(get_db().projects.find({}, {'_id': 0, 'contract_value': 1}))
    total_rm = sum(parse_contract_value(p.get('contract_value')) for p in projects)
    if total_rm >= 1_000_000.0:
        short_val = f"RM {math.floor(total_rm / 100_000.0) / 10.0:.1f}M+"
    elif total_rm >= 1_000.0:
        short_val = f"RM {math.floor(total_rm / 1_000.0):,.0f}K+"
    elif total_rm > 0:
        short_val = f"RM {total_rm:,.2f}"
    else:
        short_val = "RM 0"
    return {
        'total_rm': total_rm,
        'short_label': short_val,
        'exact_label': f"RM {total_rm:,.2f}",
    }


def get_about_media():
    """Return the About Us photo settings from MongoDB, with defaults."""
    db = get_db()
    doc = db.site_settings.find_one({'_id': 'about_media'})
    if not doc:
        return {
            'about_image': DEFAULT_ABOUT_MEDIA['about_image'],
            'operatives_images': list(DEFAULT_ABOUT_MEDIA['operatives_images']),
        }
    ops = doc.get('operatives_images') or list(DEFAULT_ABOUT_MEDIA['operatives_images'])
    while len(ops) < 4:
        ops.append(DEFAULT_ABOUT_MEDIA['operatives_images'][len(ops)])
    return {
        'about_image': doc.get('about_image') or DEFAULT_ABOUT_MEDIA['about_image'],
        'operatives_images': ops[:4],
    }


def parse_str_list(raw):
    """Parse a list, JSON array string, or newline-delimited string into stripped strings."""
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    try:
        parsed = json.loads(raw or '[]')
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if str(x).strip()]
    except Exception:
        pass
    return [s.strip() for s in str(raw or '').splitlines() if s.strip()]


def format_project(doc):
    """Return a clean dict for a project document with parsed scope_points."""
    if not doc:
        return None
    p = dict(doc)
    p.pop('_id', None)
    p['scope_points'] = parse_str_list(p.get('scope_points'))
    return p


def format_service(doc):
    """Return a clean dict for a service document with parsed bullet_points."""
    if not doc:
        return None
    s = dict(doc)
    s.pop('_id', None)
    s['bullet_points'] = parse_str_list(s.get('bullet_points'))
    return s


PROJECT_SORT = [('sort_order', 1), ('id', -1)]


def get_project_counts():
    """Return (total, ongoing, completed) project counts from MongoDB."""
    db = get_db()
    tot = db.projects.count_documents({})
    ong = db.projects.count_documents({'status': 'Ongoing'})
    comp = db.projects.count_documents({'status': 'Completed'})
    return tot, ong, comp


def get_active_services():
    """Return active services ordered by sort_order then id."""
    cursor = get_db().services.find({'is_active': 1}, {'_id': 0}).sort([('sort_order', 1), ('id', 1)])
    return [format_service(s) for s in cursor]


def format_client(doc):
    """Return a clean dict for a client document with computed monogram initials."""
    if not doc:
        return None
    c = dict(doc)
    c.pop('_id', None)
    words = [w for w in re.split(r'[\s&/()-]+', c.get('name', '')) if w]
    c['initials'] = ''.join(w[0].upper() for w in words[:2]) or 'MC'
    return c


def get_active_clients():
    """Return active clients ordered by sort_order then id."""
    cursor = get_db().clients.find({'is_active': 1}, {'_id': 0}).sort([('sort_order', 1), ('id', 1)])
    return [format_client(c) for c in cursor]


def build_company_profile_data(status='all', show_values=True, include_gallery=True, include_operatives=True):
    """Assemble full corporate profile data and live MongoDB records for the A4 HTML print view."""
    db = get_db()

    status_norm = (status or 'all').strip().lower()
    if status_norm not in ('all', 'ongoing', 'completed'):
        status_norm = 'all'

    total_projects, ongoing_count, completed_count = get_project_counts()

    proj_filter = {}
    if status_norm != 'all':
        proj_filter['status'] = {'$regex': f'^{re.escape(status_norm)}$', '$options': 'i'}

    projects = [
        format_project(doc)
        for doc in db.projects.find(proj_filter, {'_id': 0}).sort(PROJECT_SORT)
    ]

    if include_gallery and projects:
        pids = [p['id'] for p in projects]
        gallery_by_pid = {pid: [] for pid in pids}
        for img in db.project_images.find({'project_id': {'$in': pids}}, {'_id': 0}).sort([('sort_order', 1), ('id', 1)]):
            gallery_by_pid.setdefault(img['project_id'], []).append(img)
        for p in projects:
            p['gallery'] = gallery_by_pid.get(p['id'], [])
    else:
        for p in projects:
            p['gallery'] = []

    services = get_active_services()
    about_media = get_about_media()
    portfolio_summary = get_portfolio_value_summary()

    return {
        'company': {
            'name': COMPANY_INFO['company_name'],
            'short_name': 'MOHAMMAD CONSTRUCTION',
            'sub_name': '& ENGINEERING SDN. BHD.',
            'ssm_reg': COMPANY_INFO['company_reg'],
            'incorporated_date': '13th July 2023',
            'renamed_date': '26th July 2024',
            'former_name': 'Fiesta Global Sdn. Bhd.',
            'share_capital': 'RM 1,000,000.00',
            'share_capital_desc': '1,000,000 Ordinary Shares Issued (100% Cash Capital)',
            'cidb_reg': COMPANY_INFO['cidb_reg'],
            'cidb_valid': '26/12/2024 - 25/12/2026',
            'cidb_grade': COMPANY_INFO['cidb_grade'],
            'cidb_grade_detail': 'G5 - B (B04), CE (CE21), ME (M15)',
            'tendering_limit': 'Up to RM 5,000,000.00',
            'phone_primary': COMPANY_INFO['phone_primary'],
            'phone_office': COMPANY_INFO['phone_office'],
            'phone_mobile': COMPANY_INFO['phone_mobile'],
            'email_primary': COMPANY_INFO['email_primary'],
            'email_tenders': COMPANY_INFO['email_tenders'],
            'office_address': COMPANY_INFO['office_address'],
            'operating_hours': COMPANY_INFO['operating_hours'],
            'tagline': 'Versatile Steel Fabrication & Civil Construction',
            'hero_subtitle': (
                'Delivering reinforced concrete (RC) structures, steel fabrication, suction tanks & elevated water tanks (EWT), '
                'drainage & HDPE pipe systems, skim coating, and external landscaping across Peninsular Malaysia.'
            ),
            'overview_paragraphs': [
                (
                    'MOHAMMAD CONSTRUCTION & ENGINEERING SDN. BHD. (Registration No. 202301026815 (1520738-A), '
                    'incorporated on 13th July 2023 and renamed on 26th July 2024 from Fiesta Global Sdn. Bhd.) is a private '
                    'limited company in Malaysia specializing in steel fabrication, building construction, reinforced concrete (RC) '
                    'works, and infrastructure packages.'
                ),
                (
                    'Led by a team consisting of our visionary directors and dedicated technical and site personnel, we demonstrate '
                    'responsiveness and flexibility when delivering practical engineering solutions. Our management and operatives team '
                    'possess hands-on field experience and are committed to exacting quality standards that meet or exceed our clients\' expectations.'
                ),
                (
                    'We continuously strive for quality, reliability, and customer trust across every residential, water treatment, '
                    'industrial factory, and commercial project we undertake in Kuala Lumpur, Selangor, Negeri Sembilan, and Kedah.'
                ),
            ],
            'safety_summary': (
                'Every site operation is backed by our mobilized workforce wearing full personal protective equipment (PPE), '
                'high-visibility vests, safety helmets, and safety boots, conducting regular morning toolbox briefings prior to '
                'daily RC, drainage, piping, and finishing works.'
            ),
        },
        'vision': (
            'Driven by the vision of being one of the best steel fabrication and construction companies, '
            'MOHAMMAD CONSTRUCTION & ENGINEERING SDN. BHD. will continue to strive for excellence in order '
            'to fulfil the needs and satisfaction of our customers.'
        ),
        'mission': (
            'To achieve our mission, MOHAMMAD CONSTRUCTION & ENGINEERING SDN. BHD. will always provide the '
            'greatest service as well as the highest quality and workmanship in its goods and works via the '
            'devotion and commitment of its personnel.'
        ),
        'core_business': [
            ('Building & Civil Works', 'RC structures, steel fabrication, building construction N.E.C.'),
            ('Site & Finishing', 'Demolition, tiling, painting, skim coating, renovations & landscaping.'),
            ('Workforce', 'Skilled labour supply & dedicated site operatives.'),
        ],
        'cidb_categories': [
            {
                'code': 'Category B - B04',
                'grade': 'Grade G5',
                'desc': 'General Building Construction, Residential Quarters & Renovations',
            },
            {
                'code': 'Category CE - CE21',
                'grade': 'Grade G5',
                'desc': 'General Civil Engineering, RC Works, Drainage, Tanks & External Works',
            },
            {
                'code': 'Category ME - M15',
                'grade': 'Grade G5',
                'desc': 'Mechanical & Electrical Equipment, Piping Systems & Ancillary Works',
            },
            {
                'code': 'Tender Capacity',
                'grade': 'Up to RM 5,000,000',
                'desc': 'Per CIDB Grade G5 Schedule for Main & Subcontract Packages',
            },
        ],
        'leadership': {
            'directors': [
                {'name': 'Baharudin bin Maidin', 'role': 'Managing Director', 'sub': 'Director & Majority Shareholder', 'initials': 'BM'},
                {'name': 'Mohammed Tanvir Hossain', 'role': 'Managing & Financial Director', 'sub': 'Director & Shareholder', 'initials': 'TH'},
            ],
            'functional': [
                {'name': 'Yeasin', 'role': 'Operation Director', 'sub': 'Site Operations, Manpower & Execution'},
                {'name': 'MD Hemel Ahmed', 'role': 'Commercial Director', 'sub': 'Contracts, Tenders & Client Relations'},
                {'name': 'Faizal Mohamed', 'role': 'Administration', 'sub': 'Corporate Admin & Coordination'},
            ],
            'project_managers': ['MD Didar', 'Romjan Miah', 'MD Sumon', 'Zahran Nir'],
        },
        'partners': [
            {
                'sector': 'RESIDENTIAL',
                'client': 'LSH & Besteel Engtech Sdn Bhd',
                'location': 'Gemas, Negeri Sembilan',
                'summary': (
                    'Executing four concurrent packages totaling over RM 11.74 million for the Army Family Home '
                    'development in Gemas — covering RC Work, Suction Tank & EWT, Drainage System, and Skim Coating.'
                ),
            },
            {
                'sector': 'HIGH-TECH FACTORY',
                'client': 'Exyte Malaysia, JSNT2 & Kide International',
                'location': 'AT&S & Ferrotec Facilities — Kulim, Kedah',
                'summary': (
                    'Delivered the RM 5.07M HDPE Pipe & System package at AT&S Factory (Bandar Lunas, Kulim) and '
                    'currently executing the RM 7.47M External & Landscaping package, alongside skim works at Ferrotec Factory.'
                ),
            },
            {
                'sector': 'TREATMENT & VENUES',
                'client': 'ND Paper Malaysia & MaTiC Kuala Lumpur',
                'location': 'Banting, Selangor & Jalan Ampang, Kuala Lumpur',
                'summary': (
                    'Completed RM 1.61M Water & Waste Treatment Plant RC works for ND Paper Malaysia in Banting '
                    '(with China Construction Third Engineering) and the Saloma Theater & Restaurant renovation at MaTiC, KL.'
                ),
            },
        ],
        'metrics': {
            'total_projects': total_projects,
            'ongoing_count': ongoing_count,
            'completed_count': completed_count,
            'active_services': len(services),
            'portfolio_value': portfolio_summary['short_label'],
            'portfolio_exact': portfolio_summary['exact_label'],
        },
        'services': services,
        'clients': get_active_clients(),
        'projects': projects,
        'about_media': about_media,
        'options': {
            'status': status_norm,
            'show_values': bool(show_values),
            'include_gallery': bool(include_gallery),
            'include_operatives': bool(include_operatives),
            'generated_at': datetime.now().strftime('%d %b %Y, %I:%M %p'),
            'year': datetime.now().year,
        },
    }
