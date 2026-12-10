// MOHAMMAD CONSTRUCTION & ENGINEERING - Admin Interactivity
document.addEventListener('DOMContentLoaded', () => {
  const $ = (s) => document.querySelector(s);

  // 1. Cover Photo Preview & Feedback
  const coverInput = $('#cover_image_file');
  const coverPreview = $('#cover_preview_img');
  const coverUrlInput = $('#cover_image_url');
  const coverFilenameText = $('#cover_filename_text');

  if (coverInput && coverPreview) {
    coverInput.addEventListener('change', function() {
      const file = this.files[0];
      if (file) {
        const reader = new FileReader();
        reader.onload = e => {
          coverPreview.src = e.target.result;
          coverPreview.style.display = 'block';
        };
        reader.readAsDataURL(file);
        if (coverFilenameText) {
          const sizeKb = Math.round(file.size / 1024);
          coverFilenameText.textContent = `✓ Selected: ${file.name} (${sizeKb} KB)`;
        }
        if (coverUrlInput) coverUrlInput.value = ''; // Clear URL so file upload is evident
      }
    });
  }

  if (coverUrlInput && coverPreview) {
    coverUrlInput.addEventListener('input', function() {
      const val = this.value.trim();
      if (val) {
        coverPreview.src = val;
        coverPreview.style.display = 'block';
        if (coverInput) coverInput.value = '';
        if (coverFilenameText) coverFilenameText.textContent = 'Using image URL / path';
      }
    });
  }

  // 2. Multi-image gallery preview
  const galleryInput = $('#gallery_files');
  const galleryPreviews = $('#new_gallery_previews');

  if (galleryInput && galleryPreviews) {
    galleryInput.addEventListener('change', function() {
      galleryPreviews.innerHTML = '';
      const files = Array.from(this.files);
      if (files.length === 0) return;

      const countHeader = document.createElement('p');
      countHeader.style.cssText = 'width: 100%; font-size: 0.85rem; font-weight: 700; color: var(--admin-orange); margin: 0.5rem 0;';
      countHeader.textContent = `✓ ${files.length} photo(s) selected for upload:`;
      galleryPreviews.appendChild(countHeader);

      files.forEach((file, idx) => {
        const reader = new FileReader();
        reader.onload = e => {
          const div = document.createElement('div');
          div.className = 'img-preview-box';
          div.title = `${file.name} (${Math.round(file.size / 1024)} KB)`;
          const img = document.createElement('img');
          img.src = e.target.result;
          img.alt = `Preview ${idx + 1}`;
          const label = document.createElement('span');
          label.style.cssText = 'position: absolute; bottom: 0; left: 0; right: 0; background: rgba(0,0,0,0.65); color: #fff; font-size: 0.65rem; padding: 2px 4px; text-overflow: ellipsis; overflow: hidden; white-space: nowrap;';
          label.textContent = file.name;
          div.appendChild(img);
          div.appendChild(label);
          galleryPreviews.appendChild(div);
        };
        reader.readAsDataURL(file);
      });
    });
  }

  // 3. Delete gallery image via AJAX
  document.querySelectorAll('.btn-delete-gallery-img').forEach(btn => {
    btn.addEventListener('click', async function(e) {
      e.preventDefault();
      if (!confirm('Remove this photo from the project gallery?')) return;
      const id = this.dataset.imageId;
      const box = this.closest('.img-preview-box');
      try {
        const res = await fetch(`/admin/project-images/${id}/delete`, { method: 'POST' });
        const d = await res.json();
        if (d.success && box) {
          box.style.transition = 'opacity 0.3s ease';
          box.style.opacity = '0';
          setTimeout(() => box.remove(), 300);
        } else {
          alert(d.message || 'Failed to remove image.');
        }
      } catch (err) {
        alert('Server error while deleting photo.');
      }
    });
  });

  // 4. Demo Credentials Auto-Fill
  const demoBtn = $('#btnFillDemoCreds');
  if (demoBtn) {
    demoBtn.addEventListener('click', () => {
      const u = $('#username'), p = $('#password');
      if (u && p) {
        u.value = 'admin';
        p.value = 'admin123';
      }
    });
  }
});
