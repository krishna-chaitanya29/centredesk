document.querySelectorAll('form[data-confirm]').forEach(form => form.addEventListener('submit', event => {
  if (!window.confirm(form.dataset.confirm)) event.preventDefault();
}));
const attendanceRoster = document.getElementById('attendance-roster');
const attendancePeople = [...document.querySelectorAll('.attendance-person')];
const attendanceCount = document.getElementById('attendance-count');
const updateAttendanceCount = () => {
  if (!attendanceCount) return;
  const remaining = attendancePeople.filter(row => !row.querySelector('.attendance-status').value).length;
  attendanceCount.textContent = remaining ? `${remaining} to review` : 'Everyone marked';
};
const setAttendanceStatus = (row, status) => {
  const input = row.querySelector('.attendance-status');
  input.value = status;
  row.dataset.status = status || 'unmarked';
  row.dataset.dirty = String(status !== (input.dataset.original || ''));
  row.querySelectorAll('[data-status-choice]').forEach(button => {
    button.setAttribute('aria-pressed', String(button.dataset.statusChoice === status));
  });
  updateAttendanceCount();
};
attendancePeople.forEach(row => {
  row.querySelectorAll('[data-status-choice]').forEach(button => button.addEventListener('click', () => setAttendanceStatus(row, button.dataset.statusChoice)));
  row.querySelector('.attendance-person-clear')?.addEventListener('click', () => setAttendanceStatus(row, row.querySelector('.attendance-status').dataset.original || ''));
});
const markVisible = status => attendancePeople.filter(row => !row.hidden).forEach(row => setAttendanceStatus(row, status));
document.getElementById('mark-present')?.addEventListener('click', () => markVisible('present'));
document.getElementById('mark-absent')?.addEventListener('click', () => markVisible('absent'));
document.getElementById('clear-attendance')?.addEventListener('click', () => attendancePeople.forEach(row => setAttendanceStatus(row, row.querySelector('.attendance-status').dataset.original || '')));
document.getElementById('attendance-search')?.addEventListener('input', event => {
  const query = event.target.value.trim().toLocaleLowerCase();
  attendancePeople.forEach(row => { row.hidden = !row.dataset.search.includes(query); });
});
const attendanceDisplayForm = document.getElementById('attendance-display-form');
const updateAttendanceDisplay = () => {
  if (!attendanceRoster || !attendanceDisplayForm) return;
  attendanceRoster.dataset.layout = attendanceDisplayForm.querySelector('input[name="layout"]:checked').value;
  attendanceRoster.style.setProperty('--attendance-columns', attendanceDisplayForm.elements.columns.value);
  ['photo', 'code', 'kind', 'school_roll', 'guardian', 'phone'].forEach(field => {
    attendanceRoster.dataset[`show${field.replace(/_(.)/g, (_, letter) => letter.toUpperCase()).replace(/^./, letter => letter.toUpperCase())}`] = String(attendanceDisplayForm.elements[`show_${field}`].checked);
  });
};
attendanceDisplayForm?.addEventListener('change', updateAttendanceDisplay);
attendanceDisplayForm?.addEventListener('submit', async event => {
  if (!window.fetch) return;
  event.preventDefault();
  const submitter = event.submitter;
  const data = new FormData(attendanceDisplayForm);
  data.set('action', submitter?.value || 'save');
  if (submitter) submitter.disabled = true;
  try {
    const response = await fetch(attendanceDisplayForm.getAttribute('action'), {method: 'POST', body: data, headers: {'X-Requested-With': 'XMLHttpRequest'}});
    if (!response.ok) throw new Error('Could not save the view. Try again.');
    const saved = await response.json();
    attendanceDisplayForm.elements.layout.value = saved.layout;
    attendanceDisplayForm.elements.columns.value = saved.columns;
    ['photo', 'code', 'kind', 'school_roll', 'guardian', 'phone'].forEach(field => { attendanceDisplayForm.elements[`show_${field}`].checked = saved[`show_${field}`]; });
    updateAttendanceDisplay();
    document.getElementById('attendance-view-feedback').textContent = submitter?.value === 'reset' ? 'Default view restored.' : 'View saved for this account.';
  } catch (error) {
    document.getElementById('attendance-view-feedback').textContent = error.message;
  } finally { if (submitter) submitter.disabled = false; }
});
updateAttendanceDisplay();
updateAttendanceCount();
document.getElementById('copy-payment-link')?.addEventListener('click', async event => {
  try {
    await navigator.clipboard.writeText(event.currentTarget.dataset.url);
    event.currentTarget.textContent = 'Copied';
  } catch { event.currentTarget.textContent = 'Select and copy the link above'; }
});
document.getElementById('print-receipt')?.addEventListener('click', () => window.print());
const personKind = document.getElementById('id_kind');
const updatePersonFields = () => {
  if (!personKind || !document.querySelector('[data-student-field]')) return;
  const student = personKind.value === 'student';
  document.querySelectorAll('[data-student-field]').forEach(group => { group.hidden = !student; });
  const guardian = document.getElementById('id_guardian');
  if (guardian) guardian.required = student;
};
personKind?.addEventListener('change', updatePersonFields);
updatePersonFields();
const leadTeacher = document.getElementById('id_teacher');
const updateAdditionalTeachers = () => {
  if (!leadTeacher) return;
  document.querySelectorAll('input[name="additional_teachers"]').forEach(choice => {
    const isLead = choice.value === leadTeacher.value;
    if (isLead) choice.checked = false;
    choice.disabled = isLead;
    choice.closest('.choice-row').hidden = isLead;
  });
};
leadTeacher?.addEventListener('change', updateAdditionalTeachers);
updateAdditionalTeachers();

// Keep the field focused while refreshed server results appear below it.
document.querySelectorAll('form[data-live-get]').forEach(form => {
  const target = document.getElementById(form.dataset.liveGet);
  if (!target || !window.fetch) return;
  let timer;
  let pending;
  const refresh = async () => {
    pending?.abort();
    pending = new AbortController();
    const url = new URL(form.action || location.href);
    url.search = new URLSearchParams(new FormData(form)).toString();
    target.setAttribute('aria-busy', 'true');
    try {
      const response = await fetch(url, {signal: pending.signal, headers: {'X-Requested-With': 'XMLHttpRequest'}});
      if (!response.ok) throw new Error('Search is unavailable. Use the Search button to retry.');
      const page = new DOMParser().parseFromString(await response.text(), 'text/html');
      const updated = page.getElementById(target.id);
      if (!updated) throw new Error('Search results could not be read.');
      target.innerHTML = updated.innerHTML;
      history.replaceState(null, '', url);
    } catch (error) {
      if (error.name !== 'AbortError') target.textContent = error.message;
    } finally { target.removeAttribute('aria-busy'); }
  };
  form.addEventListener('submit', event => { event.preventDefault(); clearTimeout(timer); refresh(); });
  form.querySelectorAll('input[type="text"], input:not([type]), input[type="search"]').forEach(input => input.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(refresh, 300); }));
  form.querySelectorAll('select').forEach(select => select.addEventListener('change', () => { clearTimeout(timer); refresh(); }));
});

const publicSearch = document.querySelector('form[data-live-public-search]');
if (publicSearch && window.fetch) {
  const field = publicSearch.querySelector('input[name="query"]');
  const target = document.getElementById('public-live-results');
  let timer;
  let pending;
  const refresh = async () => {
    if (field.value.trim().length < 2) {
      pending?.abort();
      target.textContent = 'Enter at least 2 characters to search.';
      return;
    }
    pending?.abort();
    pending = new AbortController();
    target.setAttribute('aria-busy', 'true');
    try {
      const response = await fetch(publicSearch.getAttribute('action') || location.href, {method: 'POST', body: new FormData(publicSearch), signal: pending.signal, headers: {'X-Requested-With': 'XMLHttpRequest'}});
      if (response.status === 429) throw new Error('Too many lookups. Try again in 15 minutes.');
      if (!response.ok) throw new Error('Search is unavailable. Use the Find student button to retry.');
      const page = new DOMParser().parseFromString(await response.text(), 'text/html');
      const updated = page.getElementById('public-live-results');
      if (!updated) throw new Error('Search results could not be read.');
      target.innerHTML = updated.innerHTML;
    } catch (error) {
      if (error.name !== 'AbortError') target.textContent = error.message;
    } finally { target.removeAttribute('aria-busy'); }
  };
  publicSearch.addEventListener('submit', event => { event.preventDefault(); clearTimeout(timer); refresh(); });
  field?.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(refresh, 450); });
}
