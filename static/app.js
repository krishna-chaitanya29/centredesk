document.querySelectorAll('form[data-confirm]').forEach(form => form.addEventListener('submit', event => {
  if (!window.confirm(form.dataset.confirm)) event.preventDefault();
}));
document.getElementById('mark-present')?.addEventListener('click', () => {
  document.querySelectorAll('.attendance-status').forEach(select => { select.value = 'present'; });
});
document.getElementById('print-receipt')?.addEventListener('click', () => window.print());
