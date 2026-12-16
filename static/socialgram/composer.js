const composer = document.getElementById('composer');
if (composer) {
  const caption = composer.querySelector('#composer-caption');
  const input = composer.querySelector('#image-upload');
  const count = composer.querySelector('#composer-count');
  const preview = composer.querySelector('#composer-preview');
  const image = composer.querySelector('#preview-image');
  const fileName = composer.querySelector('#file-name');
  const remove = composer.querySelector('#remove-photo');
  let previewURL;

  function updateCount() {
    count.textContent = String(caption.value.length) + ' / ' + caption.maxLength;
    caption.setCustomValidity('');
  }

  function updatePhoto() {
    if (previewURL) URL.revokeObjectURL(previewURL);
    const file = input.files[0];
    previewURL = file ? URL.createObjectURL(file) : null;
    preview.hidden = !file;
    if (previewURL) image.src = previewURL;
    else image.removeAttribute('src');
    fileName.textContent = file ? file.name : '';
    caption.setCustomValidity('');
  }

  caption.addEventListener('input', updateCount);
  input.addEventListener('change', updatePhoto);
  remove.addEventListener('click', () => {
    input.value = '';
    updatePhoto();
    input.focus();
  });
  composer.addEventListener('submit', event => {
    if (caption.value.trim() || input.files.length) return;
    event.preventDefault();
    caption.setCustomValidity('Write a caption or add a photo.');
    caption.reportValidity();
  });
  updateCount();
  updatePhoto();
}
