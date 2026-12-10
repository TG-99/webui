import os, sys, re
from datetime import datetime, timezone
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))
from pymongo import MongoClient, ReturnDocument, ASCENDING
from werkzeug.security import generate_password_hash
from config import Config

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

    if not db.site_settings.find_one({'_id': 'about_media'}):
        db.site_settings.insert_one({
            '_id': 'about_media',
            'about_image': DEFAULT_ABOUT_MEDIA['about_image'],
            'operatives_images': list(DEFAULT_ABOUT_MEDIA['operatives_images']),
            'updated_at': now_str(),
        })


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
