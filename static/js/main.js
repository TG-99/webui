// MOHAMMAD CONSTRUCTION & ENGINEERING - Public Frontend
document.addEventListener('DOMContentLoaded', () => {
  const $ = (s, p = document) => p.querySelector(s);
  const $$ = (s, p = document) => Array.from(p.querySelectorAll(s));

  // 1. Mobile Menu
  const toggle = $('#mobileToggle'), nav = $('#navMenu');
  if (toggle && nav) toggle.onclick = () => nav.classList.toggle('active');

  // 2. Project Portfolio Filter Tabs
  const filterBtns = $$('.filter-btn'), cards = $$('.project-card');
  filterBtns.forEach(btn => {
    btn.onclick = () => {
      filterBtns.forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      const f = btn.dataset.filter.toLowerCase();
      cards.forEach(c => {
        const s = (c.dataset.status || '').toLowerCase(), cat = (c.dataset.category || '').toLowerCase();
        c.style.display = (f === 'all' || s === f || cat.includes(f)) ? 'flex' : 'none';
      });
    };
  });

  // 3. Project Detail Modal
  const modal = $('#projectModal'), modalClose = $('#modalCloseBtn');
  window.openProjectModal = async function(id) {
    if (!modal) return;
    modal.classList.add('active');
    document.body.style.overflow = 'hidden';
    $('#modalTitle').textContent = 'Loading...';

    try {
      const res = await fetch(`/api/projects/${id}`);
      const { success, project: p } = await res.json();
      if (!success || !p) return;

      $('#modalTitle').textContent = p.title;
      const st = $('#modalStatus');
      st.textContent = p.status;
      st.className = `project-status-badge project-status-inline ${p.status === 'Ongoing' ? 'badge-ongoing' : 'badge-completed'}`;
      $('#modalCategory').textContent = p.category;
      $('#modalClient').textContent = p.client_name;
      $('#modalLocation').textContent = p.location;
      $('#modalValue').textContent = p.contract_value || 'Confidential';
      $('#modalDate').textContent = `${p.start_date || 'N/A'} — ${p.completion_date || 'Ongoing'}`;
      const descEl = $('#modalDesc');
      if (descEl) {
        descEl.textContent = '';
        (p.description || '').split(/\n\n+/).forEach((para, idx) => {
          if (idx > 0) {
            descEl.appendChild(document.createElement('br'));
            descEl.appendChild(document.createElement('br'));
          }
          descEl.appendChild(document.createTextNode(para));
        });
      }

      const scopeList = $('#modalScopeList');
      if (scopeList) {
        scopeList.textContent = '';
        (p.scope_points || []).forEach(pt => {
          const li = document.createElement('li');
          li.textContent = pt;
          scopeList.appendChild(li);
        });
      }
      const pageLink = $('#modalFullPageLink');
      if (pageLink) pageLink.href = `/projects/${p.slug || p.id}`;

      const mainImg = $('#modalMainImg'), thumbs = $('#modalThumbs');
      if (mainImg) mainImg.src = p.cover_image || '';
      if (thumbs) {
        thumbs.textContent = '';
        const allImgs = [p.cover_image, ...(p.gallery || []).map(g => g.image_url)].filter(Boolean);
        allImgs.forEach((src, i) => {
          const img = document.createElement('img');
          img.src = src;
          img.alt = 'Photo';
          img.className = `modal-thumb ${i === 0 ? 'active' : ''}`;
          img.onclick = () => {
            $$('.modal-thumb', thumbs).forEach(th => th.classList.remove('active'));
            img.classList.add('active');
            if (mainImg) mainImg.src = src;
          };
          thumbs.appendChild(img);
        });
      }
    } catch (e) {
      $('#modalTitle').textContent = 'Unable to Load Details';
    }
  };

  const closeModal = () => { if (modal) { modal.classList.remove('active'); document.body.style.overflow = ''; } };
  if (modalClose) modalClose.onclick = closeModal;
  if (modal) modal.onclick = e => { if (e.target === modal) closeModal(); };
  document.addEventListener('keydown', e => { if (e.key === 'Escape') closeModal(); });

  // 4. Quick Quote Form AJAX
  const form = $('#quickQuoteForm'), feedback = $('#quoteFeedback');
  if (form) {
    form.onsubmit = async e => {
      e.preventDefault();
      const btn = $('button[type="submit"]', form);
      const prevText = btn.innerText;
      btn.disabled = true; btn.innerText = 'Submitting...';
      try {
        const res = await fetch('/api/inquiry', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(Object.fromEntries(new FormData(form).entries()))
        });
        const d = await res.json();
        if (feedback) {
          feedback.style.display = 'block';
          feedback.className = `alert alert-${d.success ? 'success' : 'danger'}`;
          feedback.textContent = d.message;
        }
        if (d.success) form.reset();
      } catch (err) {
        if (feedback) {
          feedback.style.display = 'block';
          feedback.className = 'alert alert-danger';
          feedback.textContent = 'Error sending message. Please contact us via phone or email.';
        }
      } finally {
        btn.disabled = false; btn.innerText = prevText;
      }
    };
  }

  // 5. Metric Counters
  const counters = $$('.counter-val');
  if (counters.length && 'IntersectionObserver' in window) {
    const obs = new IntersectionObserver(entries => {
      entries.forEach(entry => {
        if (!entry.isIntersecting) return;
        const target = +entry.target.dataset.target || 0;
        let cur = 0, step = Math.max(1, Math.floor(target / 40));
        const timer = setInterval(() => {
          cur = Math.min(target, cur + step);
          entry.target.textContent = cur;
          if (cur >= target) clearInterval(timer);
        }, 30);
        obs.unobserve(entry.target);
      });
    }, { threshold: 0.5 });
    counters.forEach(c => obs.observe(c));
  }
});
