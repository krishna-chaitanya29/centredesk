document.querySelectorAll('form[data-confirm]').forEach(form => form.addEventListener('submit', event => {
  if (!window.confirm(form.dataset.confirm)) event.preventDefault();
}));
const attendanceChoices = [...document.querySelectorAll('.attendance-status')];
const attendanceCount = document.getElementById('attendance-count');
const updateAttendanceCount = () => {
  if (!attendanceCount) return;
  const remaining = attendanceChoices.filter(select => !select.value).length;
  attendanceCount.textContent = remaining ? `${remaining} to review` : 'Everyone marked';
};
attendanceChoices.forEach(select => select.addEventListener('change', updateAttendanceCount));
document.getElementById('mark-present')?.addEventListener('click', () => {
  attendanceChoices.forEach(select => { if (!select.value) select.value = 'present'; });
  updateAttendanceCount();
});
document.getElementById('clear-attendance')?.addEventListener('click', () => {
  attendanceChoices.forEach(select => { select.value = select.dataset.original || ''; });
  updateAttendanceCount();
});
document.getElementById('attendance-search')?.addEventListener('input', event => {
  const query = event.target.value.trim().toLocaleLowerCase();
  document.querySelectorAll('.attendance-table tbody tr[data-search]').forEach(row => { row.hidden = !row.dataset.search.includes(query); });
});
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
