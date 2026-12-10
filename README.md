# MOHAMMAD CONSTRUCTION & ENGINEERING SDN. BHD.
### Corporate Website & Civil Engineering Project Management Portal

A full-stack corporate website and dynamic project management portal built for **MOHAMMAD CONSTRUCTION & ENGINEERING SDN. BHD.** (`202301026815 / 1520738-A`), a Malaysian construction and steel fabrication contractor registered with **CIDB Grade G5 (`0120241226-WP148385`)**.

---

## 🎨 Visual & Design System

The visual design is modeled after the **ThemeWagon Construction Company** aesthetic:
- **Color Palette:**
  - **Deep Navy & Slate Blue:** `#111c33` / `#192436` (header top bar, dark hero/footer sections, card headers)
  - **Bold Industrial Orange:** `#ff5e14` (primary buttons, section badges, hover highlights, active tab states)
  - **Crisp White & Light Gray:** `#ffffff` and `#f8f9fa` (content backgrounds, high-readability cards)
  - **Status Accents:** Ongoing in bold industrial orange (`#ff5e14`), Completed in emerald green (`#059669`)
- **Typography:**
  - Headings: Bold, uppercase condensed sans-serif (**Barlow Condensed** / **Barlow**)
  - Body Text: Clean, modern sans-serif (**Roboto**)
- **Top Utility Bar:**
  - Phone (`+60 11-2100 2014`), email (`mohammadconstruction3@gmail.com`), operating hours (`Mon - Sun: 8:00 AM - 8:00 PM`), social links (LinkedIn, Facebook, WhatsApp), and quick access to the Admin Portal.
- **Sticky Navigation Bar:**
  - Company branding, navigation links (`Home`, `About Us`, `Services`, `Projects`, `Contact`), and prominent "Get a Quote" call-to-action button.

---

## 🔐 Default Admin Login Credentials

For testing and administrating the portal:

| Field | Value |
| :--- | :--- |
| **Admin Login URL** | [http://127.0.0.1:8000/admin/login](http://127.0.0.1:8000/admin/login) |
| **Username** | `admin` *(or `admin@mohammad-construction.com`)* |
| **Password** | `admin123` |
| **Auto-Fill Feature** | A **"Click to Auto-Fill Credentials"** button is built directly onto the login page for instant 1-click testing. |

---

## 🚀 Key Features

### 1. Public Corporate Frontend
- **Home Page (`/`):**
  - **Hero Section:** Bold industrial construction background with headline *"VERSATILE STEEL FABRICATION & CIVIL CONSTRUCTION"*, company branding, SSM & CIDB Grade G5 badge, and primary action buttons.
  - **Credentials Strip:** Highlights CIDB Grade G5 (`0120241226-WP148385` — B04, CE21, M15), SSM Registration `202301026815 (1520738-A)`, RM 1,000,000 issued share capital, and Sungai Besi, KL headquarters.
  - **About Us Section:** Company background, steel fabrication & RC construction overview, real site photo with RM 26.7M+ portfolio badge, and 4 animated metrics counters.
  - **Services Grid:** 6 core capabilities (Reinforced Concrete Works, Structural Steel Fabrication, Suction Tanks & EWT, Drainage & HDPE Pipe Systems, Skim Coating & Renovations, External & Landscaping Works).
  - **Dynamic Projects Portfolio (Crucial):**
    - Pulls project data dynamically from the SQLite backend.
    - Interactive filter tabs: **All**, **Ongoing Projects** (orange badge), and **Completed Projects** (green badge), plus category pills.
    - Project cards display cover photo with hover zoom, status badges, Malaysian locations, client names, contract values, and quick action buttons.
    - **Interactive Project Modal:** Clicking "Quick Specs" opens a detailed modal with project specifications, scope checklist, and interactive multi-photo gallery with thumbnail switcher.
    - **Dedicated Project Detail Page:** Link to `/projects/<slug>` for comprehensive view.
  - **Vision, Mission & Capabilities:** 4 pillar cards covering company Vision, Mission, CIDB Grade G5 credentials, and multi-state project execution.
  - **Leadership & Organization Chart:** Profiles for Managing Director (Baharudin bin Maidin), Managing & Financial Director (Mohammed Tanvir Hossain), Operation Director (Yeasin), Commercial Director (MD Hemel Ahmed), Admin (Faizal Mohamed), and Project Managers (MD Didar, Romjan Miah, MD Sumon, Zahran Nir).
  - **Project Partners:** Developers and main contractors served (LSH, Besteel Engtech, Exyte Malaysia, JSNT2, Kide International, ND Paper Malaysia, China Construction Third Engineering, Ferrotec, Suzhou Construction Engineering Group).
  - **Quote / Contact CTA Banner:** Instant project inquiry form with live AJAX submission.
  - **Footer:** 4-column layout with SSM & CIDB registration (`202301026815 (1520738-A)` / `0120241226-WP148385`), services list, Sungai Besi, KL headquarters address, and contact details.

- **Dedicated Sub-Pages:**
  - **About Us (`/about`):** Corporate history, SSM & CIDB Grade G5 registration, vision, mission, organization chart, and site operatives team gallery.
  - **Services (`/services`):** Breakdown of core construction capabilities and CIDB Grade G5 specialization codes (`B04`, `CE21`, `M15`).
  - **Projects (`/projects`):** Full portfolio with search bar (by project name, client, or location), status filters, category dropdown, and card grid.
  - **Project Detail (`/projects/<slug>`):** Dedicated full-page presentation with photo gallery thumbnail switcher, specifications table, scope checklist, narrative, and related projects.
  - **Contact Us (`/contact`):** Official inquiry form (saved to SQLite database), headquarters contact numbers, email desks, operating hours, and embedded interactive map placeholder.

### 2. Admin Control Panel (`/admin`)
- **Authentication:** Protected by session authentication and `@login_required` decorator.
- **Dashboard Overview (`/admin`):**
  - KPI Stat cards: Total Projects, Ongoing Projects, Completed Projects, Client Inquiries (with unread counter), and Total Images.
  - Recently Added / Updated Projects table with quick edit and view shortcuts.
  - Recent Inquiries preview.
- **Project Management (CRUD):**
  - **Add Project (`/admin/projects/new`):** Project title, status (Ongoing/Completed), category dropdown, Malaysian location, client name, start and completion dates, contract value, short summary, detailed narrative, and bulleted scope points.
  - **Multi-Image Upload:** Primary cover photo (file upload or URL) with instant preview, plus multi-image gallery file upload with live previews before saving. Uploads are sent directly to ImageKit.io CDN.
  - **Manage Projects Table (`/admin/projects`):** Search and filter projects, view thumbnail, toggle status between Ongoing and Completed with a single click (`⇄`), edit, or delete.
  - **Edit Project (`/admin/projects/<id>/edit`):** Update all fields, replace cover image, add new gallery photos, and delete individual existing gallery images via AJAX with immediate DOM update.
  - **Delete Project (`/admin/projects/<id>/delete`):** Secure confirmation dialog that deletes the project record and automatically removes associated local image files from disk.
- **Inquiries Inbox (`/admin/inquiries`):**
  - View all contact and quote inquiries submitted from the public site.
  - Toggle status between "New" and "Replied".
  - Delete inquiries with confirmation.

---

## 🛠 Tech Stack

- **Backend:** Python 3 (Flask, Werkzeug, Jinja2)
- **Database:** MongoDB Atlas (`MONGODB_URI` / `MONGODB_DB_NAME`)
- **Frontend:** Responsive HTML5, CSS3 (ThemeWagon-inspired styling, Barlow Condensed & Roboto fonts), Vanilla JavaScript (no heavy runtime dependencies)
- **Media Storage:** ImageKit.io CDN via Upload & Delete API (`IMAGEKIT_PRIVATE_KEY`)

---

## 💻 How to Run

1. **Start the web application**:
   - Double click `run.bat`, or run:
     ```bash
     python app.py
     ```
2. **Open in browser**:
   - Public Website: [http://127.0.0.1:8000](http://127.0.0.1:8000)
   - Admin Control Panel: [http://127.0.0.1:8000/admin/login](http://127.0.0.1:8000/admin/login)
