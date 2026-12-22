const refreshThemeControls = () => {
  const dark = document.documentElement.dataset.theme === 'dark';
  document.querySelectorAll('[data-theme-toggle]').forEach(button => {
    button.setAttribute('aria-label', `Switch to ${dark ? 'light' : 'dark'} mode`);
    button.setAttribute('aria-pressed', String(dark));
    button.querySelector('[data-theme-label]').textContent = dark ? 'Light mode' : 'Dark mode';
  });
};
document.querySelectorAll('[data-theme-toggle]').forEach(button => button.addEventListener('click', () => {
  const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem('centredesk-theme', next); } catch { /* Session-only theme. */ }
  refreshThemeControls();
}));
window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', event => {
  try { if (localStorage.getItem('centredesk-theme')) return; } catch { return; }
  document.documentElement.dataset.theme = event.matches ? 'dark' : 'light';
  refreshThemeControls();
});
refreshThemeControls();
document.querySelectorAll('form[data-confirm]').forEach(form => form.addEventListener('submit', event => {
  if (!window.confirm(form.dataset.confirm)) event.preventDefault();
}));
const navMenus = [...document.querySelectorAll('.mobile-account-menu, .topbar-more-menu, .standalone-account-menu')];
if (navMenus.length) {
  const menuBackdrop = document.createElement('div');
  menuBackdrop.className = 'cd-menu-backdrop';
  menuBackdrop.hidden = true;
  document.body.appendChild(menuBackdrop);
  const syncMenuLock = () => {
    const openMenu = navMenus.find(menu => menu.open);
    const isOpen = Boolean(openMenu);
    menuBackdrop.hidden = !isOpen;
    document.documentElement.classList.toggle('cd-menu-open', isOpen);
    document.body.classList.toggle('cd-menu-open', isOpen);
  };
  menuBackdrop.addEventListener('click', () => {
    navMenus.forEach(menu => { menu.open = false; });
    syncMenuLock();
  });
  document.addEventListener('touchmove', event => {
    if (!document.body.classList.contains('cd-menu-open')) return;
    const panel = event.target.closest('.standalone-account-panel, .topbar-more-panel, .mobile-account-panel');
    if (!panel || panel.scrollHeight <= panel.clientHeight) {
      event.preventDefault();
    }
  }, { passive: false });
  navMenus.forEach(menu => {
    menu.addEventListener('toggle', () => {
      if (menu.open) {
        navMenus.forEach(other => { if (other !== menu) other.open = false; });
        const panel = menu.querySelector('.standalone-account-panel, .topbar-more-panel, .mobile-account-panel');
        if (panel) panel.scrollTop = 0;
      }
      syncMenuLock();
    });
    document.addEventListener('click', event => {
      if (menu.open && !menu.contains(event.target)) {
        menu.open = false;
        syncMenuLock();
      }
    });
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape' && menu.open) {
        menu.open = false;
        syncMenuLock();
        menu.querySelector('summary')?.focus();
      }
    });
  });
}
const mobileNavigation = document.querySelector('.sidebar nav');
const activeNavigationLink = mobileNavigation?.querySelector('a[aria-current="page"]');
if (mobileNavigation && activeNavigationLink && window.matchMedia('(max-width: 760px)').matches) {
  requestAnimationFrame(() => {
    const navBounds = mobileNavigation.getBoundingClientRect();
    const linkBounds = activeNavigationLink.getBoundingClientRect();
    mobileNavigation.scrollLeft += linkBounds.left - navBounds.left - (navBounds.width - linkBounds.width) / 2;
  });
}
const attendanceRoster = document.getElementById('attendance-roster');
const attendancePeople = [...document.querySelectorAll('.attendance-person')];
const attendanceCount = document.getElementById('attendance-count');
const updateAttendanceCount = () => {
  if (!attendanceCount) return;
  const remaining = attendancePeople.filter(row => !row.querySelector('.attendance-status').value).length;
  attendanceCount.textContent = remaining ? `${remaining} to review` : 'Everyone marked';
  attendanceCount.classList.toggle('needs-review', remaining > 0);
  attendanceCount.classList.toggle('complete', remaining === 0);
};
const QUICK_LABELS = { present: 'Present', absent: 'Absent', late: 'Late', excused: 'Leave' };
const setAttendanceStatus = (row, status) => {
  const input = row.querySelector('.attendance-status');
  input.value = status;
  row.dataset.status = status || 'unmarked';
  row.dataset.dirty = String(status !== (input.dataset.original || ''));
  row.querySelectorAll('[data-status-choice]').forEach(button => {
    button.setAttribute('aria-pressed', String(button.dataset.statusChoice === status));
  });
  const quickPill = row.querySelector('.attendance-quick-pill');
  if (quickPill) quickPill.textContent = QUICK_LABELS[status] || 'Tap';
  updateAttendanceCount();
};
attendancePeople.forEach(row => {
  row.querySelectorAll('[data-status-choice]').forEach(button => button.addEventListener('click', () => setAttendanceStatus(row, button.dataset.statusChoice)));
  row.querySelector('.attendance-person-clear')?.addEventListener('click', () => setAttendanceStatus(row, row.querySelector('.attendance-status').dataset.original || ''));
  let lastTapAt = 0;
  row.addEventListener('click', event => {
    if (attendanceRoster?.dataset.layout !== 'quick') return;
    if (event.target.closest('button')) return;
    const now = Date.now();
    if (now - lastTapAt < 340) {
      lastTapAt = 0;
      setAttendanceStatus(row, 'absent');
    } else {
      lastTapAt = now;
      setAttendanceStatus(row, 'present');
    }
  });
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
const attendanceQuickHint = document.getElementById('attendance-quick-hint');
const updateAttendanceDisplay = () => {
  if (!attendanceRoster || !attendanceDisplayForm) return;
  const layout = attendanceDisplayForm.querySelector('input[name="layout"]:checked').value;
  attendanceRoster.dataset.layout = layout;
  if (attendanceQuickHint) attendanceQuickHint.hidden = layout !== 'quick';
  attendanceRoster.style.setProperty('--attendance-columns', attendanceDisplayForm.elements.columns.value);
  const summaryEl = attendanceDisplayForm.closest('details')?.querySelector('summary');
  if (summaryEl) {
    const layoutLabels = { list: 'List', grid: 'Cards', quick: 'Quick grid' };
    summaryEl.textContent = `Display options (View: ${layoutLabels[layout] || layout} · ${attendanceDisplayForm.elements.columns.value} col)`;
  }
  ['photo', 'code', 'kind', 'guardian', 'phone'].forEach(field => {
    const el = attendanceDisplayForm.elements[`show_${field}`];
    if (el) attendanceRoster.dataset[`show${field.replace(/_(.)/g, (_, letter) => letter.toUpperCase()).replace(/^./, letter => letter.toUpperCase())}`] = String(el.checked);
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
    ['photo', 'code', 'kind', 'guardian', 'phone'].forEach(field => {
      const el = attendanceDisplayForm.elements[`show_${field}`];
      if (el) el.checked = saved[`show_${field}`];
    });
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
const feePresets = document.querySelector('[data-fee-presets]');
if (feePresets) {
  const balance = parseFloat(feePresets.dataset.balance || '0');
  const collectForm = document.getElementById('invoice-collect-form');
  const amountInput = collectForm?.querySelector('input[name="amount"]');
  const onlineInput = collectForm?.querySelector('input[name="online_amount"]');
  const methodSelect = collectForm?.querySelector('select[name="method"]');
  let splitMode = false;
  feePresets.querySelector('[data-preset="full-cash"]')?.addEventListener('click', () => {
    splitMode = false;
    if (amountInput) amountInput.value = balance.toFixed(2);
    if (onlineInput) onlineInput.value = '';
    if (methodSelect) methodSelect.value = 'cash';
  });
  feePresets.querySelector('[data-preset="split"]')?.addEventListener('click', () => {
    splitMode = true;
    if (methodSelect) methodSelect.value = 'cash';
    if (amountInput) {
      const half = Math.floor(balance * 50) / 100;
      amountInput.value = half > 0 ? half.toFixed(2) : '0.00';
      if (onlineInput) onlineInput.value = Math.max(1, balance - parseFloat(amountInput.value || '0')).toFixed(2);
      amountInput.focus();
      amountInput.select();
    }
  });
  amountInput?.addEventListener('input', () => {
    if (!splitMode || !onlineInput) return;
    const cash = parseFloat(amountInput.value || '0');
    const rem = balance - (Number.isFinite(cash) ? cash : 0);
    onlineInput.value = rem >= 1 ? rem.toFixed(2) : '';
  });
}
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
const filterChoiceList = fieldset => {
  const input = fieldset.querySelector('[data-choice-filter]');
  const query = (input?.value || '').trim().toLocaleLowerCase();
  let visible = 0;
  fieldset.querySelectorAll('.choice-row').forEach(row => {
    const isLead = row.dataset.leadHidden === 'true';
    const text = (row.querySelector('.choice-row-text')?.textContent || '').toLocaleLowerCase();
    const match = !isLead && (!query || text.includes(query));
    row.hidden = !match;
    if (match) visible += 1;
  });
  const empty = fieldset.querySelector('.choice-filter-empty');
  if (empty) empty.hidden = visible > 0 || fieldset.querySelectorAll('.choice-row').length === 0;
};
document.querySelectorAll('[data-choice-filter]').forEach(input => {
  const fieldset = input.closest('.choice-field');
  if (fieldset) input.addEventListener('input', () => filterChoiceList(fieldset));
});
const updateAdditionalTeachers = () => {
  if (!leadTeacher) return;
  document.querySelectorAll('input[name="additional_teachers"]').forEach(choice => {
    const isLead = choice.value === leadTeacher.value;
    if (isLead) choice.checked = false;
    choice.disabled = isLead;
    const row = choice.closest('.choice-row');
    if (row) row.dataset.leadHidden = String(isLead);
  });
  const fieldset = leadTeacher.form?.querySelector('input[name="additional_teachers"]')?.closest('.choice-field');
  if (fieldset) filterChoiceList(fieldset);
};
leadTeacher?.addEventListener('change', updateAdditionalTeachers);
updateAdditionalTeachers();

// A short delay keeps fast local searches quiet while giving slower requests clear feedback.
const loadingState = target => {
  let current;
  let timer;
  let indicator;
  const clear = () => {
    clearTimeout(timer);
    indicator?.remove();
    indicator = null;
    target.removeAttribute('aria-busy');
  };
  return {
    begin(token) {
      clear();
      current = token;
      target.setAttribute('aria-busy', 'true');
      timer = setTimeout(() => {
        if (current !== token) return;
        indicator = document.createElement('div');
        indicator.className = 'loading-indicator';
        indicator.setAttribute('role', 'status');
        indicator.textContent = 'Updating results…';
        target.prepend(indicator);
      }, 180);
    },
    end(token) {
      if (token !== undefined && current !== token) return;
      current = null;
      clear();
    }
  };
};

// Keep the field focused while refreshed server results appear below it.
document.querySelectorAll('form[data-live-get]').forEach(form => {
  const target = document.getElementById(form.dataset.liveGet);
  if (!target || !window.fetch) return;
  let timer;
  let pending;
  const loading = loadingState(target);
  const refresh = async () => {
    pending?.abort();
    const controller = new AbortController();
    pending = controller;
    const url = new URL(form.action || location.href);
    url.search = new URLSearchParams(new FormData(form)).toString();
    loading.begin(controller);
    try {
      const response = await fetch(url, {signal: controller.signal, headers: {'X-Requested-With': 'XMLHttpRequest'}});
      if (!response.ok) throw new Error('Search is unavailable. Use the Search button to retry.');
      const page = new DOMParser().parseFromString(await response.text(), 'text/html');
      const updated = page.getElementById(target.id);
      if (!updated) throw new Error('Search results could not be read.');
      if (pending !== controller) return;
      target.innerHTML = updated.innerHTML;
      history.replaceState(null, '', url);
    } catch (error) {
      if (error.name !== 'AbortError' && pending === controller) target.textContent = error.message;
    } finally { if (pending === controller) { loading.end(controller); pending = null; } }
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
  let lastQuery = '';
  const loading = loadingState(target);
  const refresh = async (force = false) => {
    const current = field.value.trim();
    if (current.length < 2) {
      pending?.abort();
      pending = null;
      loading.end();
      lastQuery = '';
      target.textContent = 'Enter at least 2 characters to search.';
      return;
    }
    if (!force && current === lastQuery) return;
    lastQuery = current;
    pending?.abort();
    const controller = new AbortController();
    pending = controller;
    loading.begin(controller);
    try {
      const response = await fetch(publicSearch.getAttribute('action') || location.href, {method: 'POST', body: new FormData(publicSearch), signal: controller.signal, headers: {'X-Requested-With': 'XMLHttpRequest'}});
      if (response.status === 429) throw new Error('Too many lookups. Try again in 15 minutes.');
      if (!response.ok) throw new Error('Search is unavailable. Use the Find student button to retry.');
      const page = new DOMParser().parseFromString(await response.text(), 'text/html');
      const updated = page.getElementById('public-live-results');
      if (!updated) throw new Error('Search results could not be read.');
      if (pending !== controller) return;
      target.innerHTML = updated.innerHTML;
    } catch (error) {
      if (error.name !== 'AbortError' && pending === controller) target.textContent = error.message;
    } finally { if (pending === controller) { loading.end(controller); pending = null; } }
  };
  publicSearch.addEventListener('submit', event => { event.preventDefault(); clearTimeout(timer); refresh(true); });
  field?.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(refresh, 450); });
}
const multiCollectForm = document.getElementById('multi-collect-form');
if (multiCollectForm) {
  const checks = [...multiCollectForm.querySelectorAll('.multi-collect-check')];
  const summary = document.getElementById('multi-collect-summary');
  const submitBtn = document.getElementById('multi-collect-submit');
  const updateMultiCollect = () => {
    let count = 0;
    let total = 0;
    checks.forEach(box => {
      const row = box.closest('.multi-collect-row');
      row?.classList.toggle('is-selected', box.checked);
      if (box.checked) {
        count += 1;
        total += parseFloat(box.dataset.amount || '0') || 0;
      }
    });
    const formatted = total.toFixed(2);
    if (summary) summary.textContent = `Selected: ${count} bill(s) · ₹${formatted}`;
    if (submitBtn) {
      submitBtn.textContent = count ? `Collect selected (₹${formatted})` : 'Collect selected';
      submitBtn.disabled = count === 0;
    }
  };
  checks.forEach(box => box.addEventListener('change', updateMultiCollect));
  document.getElementById('multi-collect-all')?.addEventListener('click', () => {
    checks.forEach(box => { box.checked = true; });
    updateMultiCollect();
  });
  document.getElementById('multi-collect-none')?.addEventListener('click', () => {
    checks.forEach(box => { box.checked = false; });
    updateMultiCollect();
  });
  updateMultiCollect();
}
const demoViewport = document.getElementById('demo-viewport');
if (demoViewport) {
  const panels = [...demoViewport.querySelectorAll('[data-scene-panel]')];
  const buttons = [...document.querySelectorAll('[data-scene-btn]')];
  const playToggle = document.getElementById('demo-play-toggle');
  const progressFill = document.getElementById('demo-progress-fill');
  const urlPill = document.getElementById('demo-url-pill');
  let activeScene = 0;
  let playing = !window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  let timer = null;
  const showScene = idx => {
    activeScene = ((idx % panels.length) + panels.length) % panels.length;
    demoViewport.dataset.scene = String(activeScene);
    panels.forEach((p, i) => p.classList.toggle('is-active', i === activeScene));
    buttons.forEach((b, i) => b.classList.toggle('is-active', i === activeScene));
    if (urlPill && panels[activeScene]?.dataset.url) {
      urlPill.textContent = panels[activeScene].dataset.url;
    }
    if (progressFill) {
      progressFill.style.transition = 'none';
      progressFill.style.width = '0%';
      requestAnimationFrame(() => requestAnimationFrame(() => {
        progressFill.style.transition = playing ? 'width 5.2s linear' : 'none';
        progressFill.style.width = playing ? '100%' : '25%';
      }));
    }
  };
  const pauseTour = () => {
    if (!playing) return;
    playing = false;
    clearInterval(timer);
    if (playToggle) {
      playToggle.textContent = 'Play tour';
      playToggle.setAttribute('aria-pressed', 'false');
    }
  };
  const scheduleNext = () => {
    clearInterval(timer);
    if (playing) timer = setInterval(() => showScene(activeScene + 1), 5200);
  };
  buttons.forEach(btn => btn.addEventListener('click', () => {
    showScene(Number(btn.dataset.sceneBtn || 0));
    scheduleNext();
  }));
  playToggle?.addEventListener('click', () => {
    playing = !playing;
    playToggle.textContent = playing ? 'Pause tour' : 'Play tour';
    playToggle.setAttribute('aria-pressed', String(playing));
    showScene(activeScene);
    scheduleNext();
  });
  if (playToggle && !playing) {
    playToggle.textContent = 'Play tour';
    playToggle.setAttribute('aria-pressed', 'false');
  }
  // Interactive attendance demo inside landing preview
  const demoAttList = document.getElementById('demo-att-list');
  const demoAttStatus = document.getElementById('demo-att-status');
  demoAttList?.addEventListener('click', event => {
    const btn = event.target.closest('[data-demo-att]');
    if (!btn) return;
    pauseTour();
    const group = btn.closest('.demo-att-pills');
    group.querySelectorAll('button').forEach(b => b.classList.remove('is-on'));
    btn.classList.add('is-on');
    if (demoAttStatus) demoAttStatus.textContent = 'Updated live in preview!';
  });
  document.getElementById('demo-att-all')?.addEventListener('click', () => {
    pauseTour();
    demoAttList?.querySelectorAll('.demo-att-pills').forEach(group => {
      group.querySelectorAll('button').forEach(b => b.classList.toggle('is-on', b.dataset.demoAtt === 'present'));
    });
    if (demoAttStatus) demoAttStatus.textContent = 'All 3 marked Present!';
  });
  // Interactive multi-month fee checkboxes inside landing preview
  const demoFeeTotal = document.getElementById('demo-fee-total');
  document.getElementById('demo-fee-list')?.addEventListener('change', () => {
    pauseTour();
    const sum = [...document.querySelectorAll('.demo-fee-box:checked')].reduce((acc, el) => acc + Number(el.value || 0), 0);
    if (demoFeeTotal) demoFeeTotal.textContent = `Total: ₹${sum.toLocaleString('en-IN')}`;
  });
  showScene(0);
  scheduleNext();
}

const waBuilder = document.getElementById('wa-campaign-builder');
if (waBuilder) {
  const form = document.getElementById('wa-campaign-form');
  const instituteName = waBuilder.dataset.instituteName || 'our centre';
  const msgInput = form?.querySelector('textarea[name="message"]');
  const previewEl = document.getElementById('wa-live-preview');
  const defaultAnnounce = `Hi {name}, update from ${instituteName}: `;
  const defaultFee = `Hi {name} ({code}), gentle reminder from ${instituteName}: fee payable now is INR {amount} (due {due_date}). View & pay here: {portal_url}`;
  const defaultUpcoming = `Hi {name} ({code}), upcoming fee installment notice from ${instituteName}: INR {next_installment_amount} is due on {next_installment_date}. View & pay here: {portal_url}`;

  const updatePreview = () => {
    if (!previewEl || !msgInput) return;
    const raw = msgInput.value.trim() || defaultAnnounce;
    const sample = raw
      .replace(/\{name\}/g, 'Aarav Sharma')
      .replace(/\{code\}/g, 'CD001')
      .replace(/\{institute\}/g, instituteName)
      .replace(/\{amount\}/g, '5000.00')
      .replace(/\{due_date\}/g, '05 Jan 2027')
      .replace(/\{payable_now\}/g, '5000.00')
      .replace(/\{overdue_amount\}/g, '5000.00')
      .replace(/\{due_today_amount\}/g, '0.00')
      .replace(/\{upcoming_amount\}/g, '5000.00')
      .replace(/\{total_outstanding\}/g, '10000.00')
      .replace(/\{next_installment_amount\}/g, '5000.00')
      .replace(/\{next_installment_date\}/g, '05 Mar 2027')
      .replace(/\{portal_url\}/g, 'https://centerdeskapp.duckdns.org/pay/...');
    previewEl.textContent = sample;
  };

  const syncFeeDefaultMessage = () => {
    if (!msgInput) return;
    const mode = form?.querySelector('input[name="mode"]:checked')?.value || 'all';
    const scope = form?.querySelector('select[name="fee_scope"]')?.value || 'all_due';
    const val = msgInput.value.trim();
    const isBuiltIn = !val || val === defaultAnnounce.trim() || val === defaultFee.trim() || val === defaultUpcoming.trim();
    if (!isBuiltIn) return;
    if (mode === 'fee_due') {
      msgInput.value = scope === 'upcoming_only' ? defaultUpcoming : defaultFee;
    } else {
      msgInput.value = defaultAnnounce;
    }
  };

  const syncSections = () => {
    const mode = form?.querySelector('input[name="mode"]:checked')?.value || 'all';
    const toggle = (name, show) => {
      const el = form?.querySelector(`[data-wa-section="${name}"]`);
      if (el) el.hidden = !show;
    };
    toggle('fee_due', mode === 'fee_due');
    toggle('batches', mode === 'custom' || mode === 'fee_due');
    toggle('roles', mode === 'custom');
    toggle('students', mode === 'custom' || mode === 'fee_due');
    toggle('teachers', mode === 'custom');
  };

  form?.querySelectorAll('input[name="mode"]').forEach(radio => {
    radio.addEventListener('change', () => {
      syncSections();
      syncFeeDefaultMessage();
      updatePreview();
    });
  });
  form?.querySelector('select[name="fee_scope"]')?.addEventListener('change', () => {
    syncFeeDefaultMessage();
    updatePreview();
  });
  msgInput?.addEventListener('input', updatePreview);
  waBuilder.querySelectorAll('.wa-token-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      if (!msgInput) return;
      const token = btn.dataset.token || '';
      const start = msgInput.selectionStart ?? msgInput.value.length;
      const end = msgInput.selectionEnd ?? msgInput.value.length;
      const before = msgInput.value.slice(0, start);
      const needsSpace = before.length > 0 && !/\s$/.test(before);
      const insert = (needsSpace ? ' ' : '') + token;
      msgInput.value = before + insert + msgInput.value.slice(end);
      msgInput.focus();
      msgInput.selectionStart = msgInput.selectionEnd = start + insert.length;
      updatePreview();
    });
  });
  syncSections();
  updatePreview();
}

const waRunner = document.getElementById('wa-queue-runner');
if (waRunner && document.getElementById('wa-current-card')) {
  const queue = JSON.parse(document.getElementById('wa-queue-data')?.textContent || '[]');
  const openBtn = document.getElementById('wa-open-current-btn');
  const markNextBtn = document.getElementById('wa-mark-next-btn');
  const skipBtn = document.getElementById('wa-skip-btn');
  const sentCountEl = document.getElementById('wa-sent-count');
  const idxEl = document.getElementById('wa-current-index');
  const nameEl = document.getElementById('wa-current-name');
  const subEl = document.getElementById('wa-current-sub');
  const msgEl = document.getElementById('wa-current-msg');

  let currentIndex = 0;
  let completedCount = 0;

  const setStatusBadge = (index, label, tone) => {
    const badge = waRunner.querySelector(`[data-wa-status="${index}"]`);
    if (!badge) return;
    badge.textContent = label;
    badge.className = `badge ${tone}`;
  };

  const renderCurrent = () => {
    if (sentCountEl) sentCountEl.textContent = String(completedCount);
    if (currentIndex >= queue.length) {
      if (idxEl) idxEl.textContent = 'Done';
      if (nameEl) nameEl.textContent = `Finished ${completedCount} of ${queue.length} chats`;
      if (subEl) subEl.textContent = '';
      if (markNextBtn) markNextBtn.disabled = true;
      if (skipBtn) skipBtn.disabled = true;
      if (openBtn) openBtn.style.display = 'none';
      return;
    }
    const item = queue[currentIndex];
    if (idxEl) idxEl.textContent = `${currentIndex + 1} of ${queue.length}`;
    if (nameEl) nameEl.textContent = item.name;
    if (subEl) subEl.textContent = `${item.code} · ${item.kind} · ${item.phone}`;
    if (msgEl) msgEl.textContent = item.message;
    if (openBtn) openBtn.href = item.url;
  };

  markNextBtn?.addEventListener('click', () => {
    if (currentIndex >= queue.length) return;
    setStatusBadge(currentIndex, 'Opened', 'success');
    completedCount += 1;
    currentIndex += 1;
    renderCurrent();
  });

  skipBtn?.addEventListener('click', () => {
    if (currentIndex >= queue.length) return;
    setStatusBadge(currentIndex, 'Skipped', 'neutral');
    currentIndex += 1;
    renderCurrent();
  });

  renderCurrent();
}

const subCheckout = document.getElementById('self-serve-checkout');
if (subCheckout) {
  const qrImg = document.getElementById('sub-upi-qr-img');
  const amountEl = document.getElementById('sub-checkout-amount');
  const planSel = subCheckout.querySelector('select[name="plan"]');
  const cycleSel = subCheckout.querySelector('select[name="billing_cycle"]');
  const qrBase = subCheckout.dataset.qrBase || '';
  const planPrices = JSON.parse(document.getElementById('sub-plan-prices')?.textContent || '{}');
  const updateCheckoutPreview = () => {
    const plan = planSel?.value || 'starter';
    const cycle = cycleSel?.value || 'monthly';
    const info = planPrices[plan] || { label: plan, monthly: 499, annual: 4990 };
    const total = cycle === 'annual' ? info.annual : info.monthly;
    if (amountEl) {
      amountEl.textContent = `${info.label} · ${cycle === 'annual' ? 'Annual' : 'Monthly'} · ₹${Number(total).toLocaleString('en-IN')}`;
    }
    if (qrImg && qrBase) {
      qrImg.src = `${qrBase}?plan=${encodeURIComponent(plan)}&cycle=${encodeURIComponent(cycle)}`;
    }
  };
  planSel?.addEventListener('change', updateCheckoutPreview);
  cycleSel?.addEventListener('change', updateCheckoutPreview);
  updateCheckoutPreview();
}

const photoStatusBox = document.getElementById('photo-processing-status');
if (photoStatusBox) {
  const form = photoStatusBox.closest('form');
  const previewImg = document.getElementById('photo-preview-img');
  const titleEl = document.getElementById('photo-status-title');
  const subEl = document.getElementById('photo-status-sub');
  const submitBtn = document.getElementById('record-submit-btn');
  const fileInputs = form ? [...form.querySelectorAll('input[type="file"]')] : [];

  fileInputs.forEach(input => {
    input.addEventListener('change', () => {
      const file = input.files?.[0];
      if (!file) return;
      photoStatusBox.hidden = false;
      photoStatusBox.classList.add('is-processing');
      if (titleEl) titleEl.textContent = 'Processing photo preview…';
      if (subEl) subEl.textContent = `${file.name} (${(file.size / 1024 / 1024).toFixed(2)} MB) · Preparing thumbnail…`;
      const reader = new FileReader();
      reader.onload = e => {
        if (previewImg && e.target?.result) previewImg.src = e.target.result;
        photoStatusBox.classList.remove('is-processing');
        if (titleEl) titleEl.textContent = 'Photo ready to save';
        if (subEl) subEl.textContent = `${file.name} (${Math.round(file.size / 1024)} KB) · Will be compressed automatically on save.`;
      };
      reader.readAsDataURL(file);
    });
  });

  form?.addEventListener('submit', () => {
    const hasFile = fileInputs.some(inp => inp.files && inp.files.length > 0);
    if (submitBtn) {
      submitBtn.disabled = true;
      submitBtn.innerHTML = `<span class="btn-spinner" aria-hidden="true"></span> ${hasFile ? 'Processing photo & saving…' : 'Saving…'}`;
    }
    if (hasFile) {
      photoStatusBox.hidden = false;
      photoStatusBox.classList.add('is-processing');
      if (titleEl) titleEl.textContent = 'Compressing & uploading photo…';
      if (subEl) subEl.textContent = 'Please wait a moment while we optimize the image.';
    }
  });
}

const feeTabsShell = document.querySelector('[data-fee-tabs]');
if (feeTabsShell) {
  const tabBtns = feeTabsShell.querySelectorAll('[data-fee-tab]');
  const tabPanels = feeTabsShell.querySelectorAll('[data-fee-panel]');
  const activateTab = name => {
    tabBtns.forEach(btn => {
      const active = btn.dataset.feeTab === name;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-selected', active ? 'true' : 'false');
    });
    tabPanels.forEach(panel => {
      panel.hidden = panel.dataset.feePanel !== name;
    });
    const url = new URL(window.location.href);
    url.searchParams.set('tab', name);
    window.history.replaceState({}, '', url);
  };
  tabBtns.forEach(btn => {
    btn.addEventListener('click', () => activateTab(btn.dataset.feeTab));
  });
}

const qcModal = document.getElementById('quick-collect-modal');
if (qcModal) {
  const qcAction = document.getElementById('qc-action');
  const qcInvoiceId = document.getElementById('qc-invoice-id');
  const qcStudentId = document.getElementById('qc-student-id');
  const qcIdemKey = document.getElementById('qc-idem-key');
  const qcSubtitle = document.getElementById('qc-subtitle');
  const qcMethod = document.getElementById('qc-method');
  const qcAmount = document.getElementById('qc-amount');
  const qcRef = document.getElementById('qc-ref');
  const qcRefWrap = document.getElementById('qc-ref-wrap');
  const qcFullLink = document.getElementById('qc-full-link');
  const qcClose = document.getElementById('qc-close-btn');

  const syncQcRefVisibility = () => {
    if (!qcRefWrap || !qcMethod) return;
    const isCash = qcMethod.value === 'cash';
    qcRefWrap.hidden = isCash;
  };
  const qcModeBtns = [...qcModal.querySelectorAll('[data-qc-mode]')];
  const setQcMode = (mode, focusInput = false) => {
    qcModeBtns.forEach(b => b.classList.toggle('is-active', b.dataset.qcMode === mode));
    const fullBal = qcModal.dataset.fullBalance || '';
    if (mode === 'full-cash') {
      if (qcMethod) qcMethod.value = 'cash';
      if (qcAmount) qcAmount.value = fullBal;
      if (qcRef) qcRef.value = '';
    } else if (mode === 'part-cash') {
      if (qcMethod) qcMethod.value = 'cash';
      if (qcAmount) {
        qcAmount.value = '';
        if (focusInput) qcAmount.focus();
      }
      if (qcRef) qcRef.value = '';
    } else if (mode === 'upi') {
      if (qcMethod) qcMethod.value = 'upi';
      if (qcAmount && !qcAmount.value) qcAmount.value = fullBal;
    }
    syncQcRefVisibility();
    if (mode === 'upi' && focusInput && qcRef) qcRef.focus();
  };
  qcModeBtns.forEach(btn => btn.addEventListener('click', () => setQcMode(btn.dataset.qcMode, true)));
  qcMethod?.addEventListener('change', () => {
    syncQcRefVisibility();
    if (qcMethod.value === 'upi') {
      qcModeBtns.forEach(b => b.classList.toggle('is-active', b.dataset.qcMode === 'upi'));
    } else if (qcMethod.value === 'cash') {
      const fullBal = parseFloat(qcModal.dataset.fullBalance || '0');
      const cur = parseFloat(qcAmount?.value || '0');
      const mode = (fullBal > 0 && cur > 0 && cur < fullBal) ? 'part-cash' : 'full-cash';
      qcModeBtns.forEach(b => b.classList.toggle('is-active', b.dataset.qcMode === mode));
    } else {
      qcModeBtns.forEach(b => b.classList.remove('is-active'));
    }
  });

  document.addEventListener('click', e => {
    const stuBtn = e.target.closest('[data-student-collect]');
    if (stuBtn) {
      if (qcAction) qcAction.value = 'collect_student';
      if (qcStudentId) qcStudentId.value = stuBtn.dataset.studentId || '';
      if (qcInvoiceId) qcInvoiceId.value = '';
      if (qcIdemKey) qcIdemKey.value = (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()));
      if (qcSubtitle) qcSubtitle.textContent = `${stuBtn.dataset.studentName || ''} · ${stuBtn.dataset.monthsSummary || 'Auto-applied oldest dues first'}`;
      const maxBal = stuBtn.dataset.balance || '';
      const payableNowVal = parseFloat(stuBtn.dataset.payableNow || '0');
      qcModal.dataset.fullBalance = payableNowVal > 0 ? stuBtn.dataset.payableNow : maxBal;
      if (qcAmount) qcAmount.max = maxBal;
      setQcMode('full-cash', false);
      if (qcFullLink) qcFullLink.href = stuBtn.dataset.fullUrl || '#';
      if (typeof qcModal.showModal === 'function') qcModal.showModal();
      return;
    }
    const trigger = e.target.closest('[data-quick-collect]');
    if (!trigger) return;
    if (qcAction) qcAction.value = 'quick_collect';
    if (qcInvoiceId) qcInvoiceId.value = trigger.dataset.invoiceId || '';
    if (qcStudentId) qcStudentId.value = '';
    if (qcIdemKey) qcIdemKey.value = (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()));
    if (qcSubtitle) qcSubtitle.textContent = `${trigger.dataset.studentName || ''} · ${trigger.dataset.invoiceNumber || ''}`;
    qcModal.dataset.fullBalance = trigger.dataset.balance || '';
    if (qcAmount) qcAmount.max = trigger.dataset.balance || '';
    setQcMode('full-cash', false);
    if (qcFullLink) qcFullLink.href = trigger.dataset.fullUrl || '#';
    if (typeof qcModal.showModal === 'function') qcModal.showModal();
  });
  qcClose?.addEventListener('click', () => qcModal.close());
  qcModal.addEventListener('click', e => {
    if (e.target === qcModal) qcModal.close();
  });
}

const unifiedForm = document.getElementById('unified-collect-form');
if (unifiedForm) {
  const methodEl = document.getElementById('unified-method');
  const refWrap = document.getElementById('unified-ref-wrap');
  const syncUnifiedRef = () => {
    if (!refWrap || !methodEl) return;
    refWrap.hidden = methodEl.value === 'cash';
  };
  methodEl?.addEventListener('change', syncUnifiedRef);
  syncUnifiedRef();

  const uChecks = [...unifiedForm.querySelectorAll('.multi-collect-check')];
  const uAmount = document.getElementById('unified-amount');
  const uHint = document.getElementById('unified-alloc-hint');
  const fullTotal = unifiedForm.dataset.fullTotal || '0';
  const syncSelectedAmount = () => {
    const picked = uChecks.filter(c => c.checked);
    if (picked.length > 0) {
      const sum = picked.reduce((acc, c) => acc + (parseFloat(c.dataset.amount || '0') || 0), 0);
      if (uAmount) uAmount.value = sum.toFixed(2);
      if (uHint) uHint.textContent = `Applying to ${picked.length} selected bill(s) (₹${sum.toFixed(2)}).`;
    } else {
      if (uAmount) uAmount.value = fullTotal;
      if (uHint) uHint.textContent = 'Automatically applied to oldest unpaid bills first.';
    }
  };
  uChecks.forEach(c => c.addEventListener('change', syncSelectedAmount));
  unifiedForm.querySelectorAll('[data-fill-unified-amount]').forEach(btn => {
    btn.addEventListener('click', () => {
      uChecks.forEach(c => { c.checked = false; });
      if (uAmount) uAmount.value = btn.dataset.fillUnifiedAmount || fullTotal;
      if (uHint) uHint.textContent = 'Automatically applied to oldest unpaid bills first.';
    });
  });
}

const wfModal = document.getElementById('waive-fee-modal');
if (wfModal) {
  const wfInvoiceId = document.getElementById('wf-invoice-id');
  const wfSubtitle = document.getElementById('wf-subtitle');
  const wfBalance = document.getElementById('wf-balance');
  const wfReason = document.getElementById('wf-reason');
  const wfClose = document.getElementById('wf-close-btn');

  document.addEventListener('click', e => {
    const trigger = e.target.closest('[data-waive-fee]');
    if (!trigger) return;
    if (wfInvoiceId) wfInvoiceId.value = trigger.dataset.invoiceId || '';
    if (wfSubtitle) wfSubtitle.textContent = `${trigger.dataset.studentName || ''} · ${trigger.dataset.invoiceLabel || ''}`;
    if (wfBalance) wfBalance.textContent = `₹${trigger.dataset.balance || '0'}`;
    if (wfReason) wfReason.value = '';
    if (typeof wfModal.showModal === 'function') wfModal.showModal();
  });
  wfClose?.addEventListener('click', () => wfModal.close());
  wfModal.addEventListener('click', e => {
    if (e.target === wfModal) wfModal.close();
  });
}

const platSearch = document.getElementById('platform-inst-search');
const platPills = document.querySelectorAll('[data-platform-status]');
if (platSearch || platPills.length) {
  let activeStatus = 'all';
  const filterInstitutes = () => {
    const q = (platSearch?.value || '').trim().toLowerCase();
    document.querySelectorAll('[data-inst-row], [data-inst-card]').forEach(el => {
      const matchesQ = !q || (el.dataset.search || '').includes(q);
      const matchesS = activeStatus === 'all'
        || (activeStatus === 'overlimit' ? el.dataset.overlimit === 'overlimit'
          : activeStatus === 'expiring' ? el.dataset.expiring === 'expiring'
          : el.dataset.writable === activeStatus);
      el.hidden = !(matchesQ && matchesS);
    });
  };
  platSearch?.addEventListener('input', filterInstitutes);
  platPills.forEach(btn => {
    btn.addEventListener('click', () => {
      activeStatus = btn.dataset.platformStatus || 'all';
      platPills.forEach(b => b.classList.toggle('is-active', b === btn));
      filterInstitutes();
    });
  });
}

const analyticsDataEl = document.getElementById('overview-analytics-data');
if (analyticsDataEl) {
  const customToggle = document.getElementById('analytics-custom-toggle');
  const customDates = document.getElementById('analytics-custom-dates');
  const rangeInput = document.getElementById('analytics-range-input');
  customToggle?.addEventListener('click', () => {
    const isHidden = customDates?.hasAttribute('hidden');
    if (isHidden) {
      customDates?.removeAttribute('hidden');
      if (rangeInput) rangeInput.value = 'custom';
      customToggle.classList.add('active');
    } else {
      customDates?.setAttribute('hidden', '');
    }
  });

  const data = JSON.parse(analyticsDataEl.textContent || '{}');
  const fmtInr = n => `₹${Math.round(Number(n) || 0).toLocaleString('en-IN')}`;
  const svgNs = 'http://www.w3.org/2000/svg';
  const el = (tag, attrs = {}) => {
    const node = document.createElementNS(svgNs, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
    return node;
  };

  const attachTooltip = (container, items, renderHtml) => {
    const tip = document.createElement('div');
    tip.className = 'analytics-tooltip';
    tip.hidden = true;
    container.appendChild(tip);
    return {
      show(idx, clientX, clientY) {
        if (!items[idx]) return;
        tip.innerHTML = renderHtml(items[idx]);
        tip.hidden = false;
        const rect = container.getBoundingClientRect();
        const tipW = tip.offsetWidth || 165;
        const tipH = tip.offsetHeight || 66;
        const relX = clientX - rect.left;
        const relY = clientY - rect.top;
        const x = relX + tipW + 18 > rect.width ? Math.max(8, relX - tipW - 14) : Math.max(8, relX + 14);
        const y = Math.min(Math.max(6, relY - tipH - 12), Math.max(6, rect.height - tipH - 6));
        tip.style.left = `${x}px`;
        tip.style.top = `${y}px`;
      },
      hide() { tip.hidden = true; },
    };
  };

  // Helper: smooth monotone cubic bezier SVG path (EvilCharts aesthetic)
  const buildSmoothPath = (pts) => {
    if (!pts.length) return '';
    if (pts.length === 1) return `M${pts[0].x.toFixed(1)},${pts[0].y.toFixed(1)}`;
    let d = `M${pts[0].x.toFixed(1)},${pts[0].y.toFixed(1)}`;
    for (let i = 0; i < pts.length - 1; i++) {
      const p0 = pts[Math.max(0, i - 1)];
      const p1 = pts[i];
      const p2 = pts[i + 1];
      const p3 = pts[Math.min(pts.length - 1, i + 2)];
      const cp1x = p1.x + (p2.x - p0.x) / 6;
      const cp1y = p1.y + (p2.y - p0.y) / 6;
      const cp2x = p2.x - (p3.x - p1.x) / 6;
      const cp2y = p2.y - (p3.y - p1.y) / 6;
      d += ` C${cp1x.toFixed(1)},${cp1y.toFixed(1)} ${cp2x.toFixed(1)},${cp2y.toFixed(1)} ${p2.x.toFixed(1)},${p2.y.toFixed(1)}`;
    }
    return d;
  };

  const prefersReducedMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  // 0. Today's Attendance Radial Gauge (animated sweep + glow)
  const gaugeWrap = document.getElementById('chart-att-gauge');
  if (gaugeWrap) {
    const pct = Math.max(0, Math.min(100, Number(data.att_percent) || 0));
    const r = 54, c = 2 * Math.PI * r;
    const targetOffset = c * (1 - pct / 100);
    const svg = el('svg', { viewBox: '0 0 140 140', class: 'att-gauge-svg', role: 'img', 'aria-label': `Today attendance ${pct}%` });
    const defs = el('defs');
    const grad = el('linearGradient', { id: 'attGaugeGrad', x1: '0%', y1: '0%', x2: '100%', y2: '100%' });
    grad.appendChild(el('stop', { offset: '0%', 'stop-color': pct >= 75 ? '#10b981' : pct >= 50 ? '#f59e0b' : '#ef4444' }));
    grad.appendChild(el('stop', { offset: '100%', 'stop-color': pct >= 75 ? '#34d399' : pct >= 50 ? '#fbbf24' : '#fb7185' }));
    defs.appendChild(grad);
    svg.appendChild(defs);
    svg.appendChild(el('circle', { cx: 70, cy: 70, r, fill: 'none', stroke: 'var(--surface-subtle)', 'stroke-width': 12 }));
    svg.appendChild(el('circle', { cx: 70, cy: 70, r: r - 11, fill: 'none', stroke: 'var(--border)', 'stroke-width': 1, 'stroke-dasharray': '2 5', opacity: 0.65 }));
    if (pct > 0) {
      const arc = el('circle', {
        cx: 70, cy: 70, r, fill: 'none', stroke: 'url(#attGaugeGrad)', 'stroke-width': 12.5,
        'stroke-linecap': 'round', 'stroke-dasharray': c, 'stroke-dashoffset': prefersReducedMotion ? targetOffset : c,
        transform: 'rotate(-90 70 70)',
        style: `filter: drop-shadow(0 0 7px rgba(16,185,129,0.28)); transition: stroke-dashoffset 0.9s cubic-bezier(0.22,1,0.36,1);`,
      });
      svg.appendChild(arc);
      if (!prefersReducedMotion) {
        requestAnimationFrame(() => requestAnimationFrame(() => arc.setAttribute('stroke-dashoffset', String(targetOffset))));
      }
    }
    const big = el('text', { x: 70, y: 72, 'text-anchor': 'middle', class: 'att-gauge-num' });
    big.textContent = `${pct}%`;
    const sub = el('text', { x: 70, y: 90, 'text-anchor': 'middle', class: 'att-gauge-sub' });
    sub.textContent = 'PRESENT';
    svg.appendChild(big);
    svg.appendChild(sub);
    gaugeWrap.appendChild(svg);
  }

  // 1. Collections vs. Billed Bar Chart (EvilCharts hatch pattern, gradient, focus-dimming, crosshair)
  const feeWrap = document.getElementById('chart-fee-trend');
  if (feeWrap && Array.isArray(data.fee_series) && data.fee_series.length) {
    const series = data.fee_series;
    const maxVal = Math.max(100, ...series.map(d => Math.max(d.collected || 0, d.billed || 0)));
    const W = 680, H = 228, padL = 56, padR = 26, padT = 18, padB = 34;
    const plotW = W - padL - padR, plotH = H - padT - padB;
    const svg = el('svg', { viewBox: `0 0 ${W} ${H}`, class: 'analytics-svg', role: 'img', 'aria-label': 'Collections versus billed chart' });

    const defs = el('defs');
    const cGrad = el('linearGradient', { id: 'cdCollectedGrad', x1: '0', y1: '0', x2: '0', y2: '1' });
    cGrad.appendChild(el('stop', { offset: '0%', 'stop-color': '#10b981' }));
    cGrad.appendChild(el('stop', { offset: '100%', 'stop-color': '#059669', 'stop-opacity': '0.82' }));
    defs.appendChild(cGrad);

    const bGrad = el('linearGradient', { id: 'cdBilledGrad', x1: '0', y1: '0', x2: '0', y2: '1' });
    bGrad.appendChild(el('stop', { offset: '0%', 'stop-color': '#6366f1', 'stop-opacity': '0.9' }));
    bGrad.appendChild(el('stop', { offset: '100%', 'stop-color': '#818cf8', 'stop-opacity': '0.48' }));
    defs.appendChild(bGrad);

    const hatch = el('pattern', { id: 'cdBilledHatch', width: 6, height: 6, patternUnits: 'userSpaceOnUse', patternTransform: 'rotate(45)' });
    hatch.appendChild(el('rect', { width: 6, height: 6, fill: 'url(#cdBilledGrad)' }));
    hatch.appendChild(el('line', { x1: 0, y1: 0, x2: 0, y2: 6, stroke: 'rgba(255,255,255,0.28)', 'stroke-width': 2 }));
    defs.appendChild(hatch);
    svg.appendChild(defs);

    for (let g = 0; g <= 3; g++) {
      const y = padT + (plotH * g) / 3;
      const val = maxVal * (1 - g / 3);
      svg.appendChild(el('line', { x1: padL, y1: y, x2: W - padR, y2: y, class: 'chart-grid' }));
      const txt = el('text', { x: padL - 8, y: y + 4, 'text-anchor': 'end', class: 'chart-axis-text' });
      txt.textContent = val >= 1000 ? `₹${Math.round(val / 1000)}k` : `₹${Math.round(val)}`;
      svg.appendChild(txt);
    }

    const crosshair = el('line', { x1: padL, y1: padT, x2: padL, y2: padT + plotH, class: 'chart-crosshair' });
    svg.appendChild(crosshair);

    const tip = attachTooltip(feeWrap, series, d => {
      const pct = d.billed > 0 ? Math.round((d.collected / d.billed) * 100) : (d.collected > 0 ? 100 : 0);
      return `<strong style="display:block;margin-bottom:4px;">${d.label}</strong>`
        + `<div class="tip-row"><span><i class="tip-dot" style="background:#10b981;"></i>Collected</span><strong>${fmtInr(d.collected)}</strong></div>`
        + `<div class="tip-row"><span><i class="tip-dot" style="background:#6366f1;"></i>Billed</span><strong>${fmtInr(d.billed)}</strong></div>`
        + `<div class="tip-row" style="margin-top:3px;padding-top:3px;border-top:1px solid var(--border);"><span class="muted">Rate</span><strong>${pct}%</strong></div>`;
    });
    const slotW = plotW / series.length;
    const barW = Math.max(3, Math.min(20, slotW * 0.34));
    const labelEvery = Math.max(1, Math.ceil(series.length / 8));
    const barGroups = [];

    series.forEach((d, idx) => {
      const cx = padL + slotW * idx + slotW / 2;
      const hB = Math.max(0, (d.billed / maxVal) * plotH);
      const hC = Math.max(0, (d.collected / maxVal) * plotH);
      const g = el('g');
      const delay = `${Math.min(idx * 28, 360)}ms`;
      if (hB > 0) {
        const bRect = el('rect', { x: cx - barW - 1.5, y: padT + plotH - hB, width: barW, height: hB, rx: 4, fill: 'url(#cdBilledHatch)', class: 'cd-bar', style: `animation-delay:${delay};` });
        g.appendChild(bRect);
      }
      if (hC > 0) {
        const cRect = el('rect', { x: cx + 1.5, y: padT + plotH - hC, width: barW, height: hC, rx: 4, fill: 'url(#cdCollectedGrad)', class: 'cd-bar', style: `animation-delay:${delay};` });
        g.appendChild(cRect);
      }
      barGroups.push(g);
      svg.appendChild(g);
      const isLast = idx === series.length - 1;
      const tooCloseToLast = !isLast && (series.length - 1 - idx) < Math.max(2, Math.floor(labelEvery / 2));
      if ((idx % labelEvery === 0 && !tooCloseToLast) || isLast) {
        const lbl = el('text', { x: cx, y: H - 10, 'text-anchor': isLast ? 'end' : 'middle', class: 'chart-axis-text' });
        lbl.textContent = d.label;
        svg.appendChild(lbl);
      }
      const hit = el('rect', { x: padL + slotW * idx, y: padT, width: slotW, height: plotH, fill: 'transparent', style: 'cursor:pointer' });
      hit.addEventListener('mousemove', e => {
        svg.classList.add('is-hovering');
        crosshair.setAttribute('x1', String(cx));
        crosshair.setAttribute('x2', String(cx));
        crosshair.classList.add('is-visible');
        barGroups.forEach((bg, bi) => bg.querySelectorAll('.cd-bar').forEach(r => r.classList.toggle('is-active', bi === idx)));
        tip.show(idx, e.clientX, e.clientY);
      });
      hit.addEventListener('mouseleave', () => {
        svg.classList.remove('is-hovering');
        crosshair.classList.remove('is-visible');
        barGroups.forEach(bg => bg.querySelectorAll('.cd-bar').forEach(r => r.classList.remove('is-active')));
        tip.hide();
      });
      svg.appendChild(hit);
    });
    feeWrap.appendChild(svg);
  } else if (feeWrap) {
    feeWrap.innerHTML = '<p class="muted">No fee activity in this period.</p>';
  }

  // 2. Payment Method Mix Interactive Donut (slice expand + synchronized legend + live center readout)
  const mixWrap = document.getElementById('chart-payment-mix');
  if (mixWrap && Array.isArray(data.method_mix)) {
    const total = data.method_mix.reduce((s, m) => s + (m.value || 0), 0);
    if (total <= 0) {
      mixWrap.innerHTML = '<p class="muted">No confirmed payments recorded in this period.</p>';
    } else {
      const r = 46, c = 2 * Math.PI * r;
      let offset = 0;
      const svg = el('svg', { viewBox: '0 0 136 136', class: 'analytics-donut', role: 'img', 'aria-label': 'Payment method mix' });
      svg.appendChild(el('circle', { cx: 68, cy: 68, r, fill: 'none', stroke: 'var(--surface-subtle)', 'stroke-width': 15 }));
      const centerTxt = el('text', { x: 68, y: 67, 'text-anchor': 'middle', class: 'chart-donut-center' });
      const defaultCenter = total >= 1000 ? `₹${Math.round(total / 1000)}k` : fmtInr(total);
      centerTxt.textContent = defaultCenter;
      const centerSub = el('text', { x: 68, y: 83, 'text-anchor': 'middle', class: 'chart-axis-text', style: 'font-size:9px;letter-spacing:0.06em;text-transform:uppercase;' });
      centerSub.textContent = 'TOTAL';

      const segEls = [];
      const rowEls = [];
      const setActiveSlice = (idx) => {
        if (idx === null) {
          svg.classList.remove('is-hovering');
          segEls.forEach(s => { s.classList.remove('is-active'); s.setAttribute('stroke-width', '15'); });
          rowEls.forEach(rw => rw.classList.remove('is-active'));
          centerTxt.textContent = defaultCenter;
          centerSub.textContent = 'TOTAL';
          return;
        }
        const m = data.method_mix[idx];
        const pct = Math.round((m.value / total) * 100);
        svg.classList.add('is-hovering');
        segEls.forEach((s, si) => {
          const active = si === idx;
          s.classList.toggle('is-active', active);
          s.setAttribute('stroke-width', active ? '19' : '15');
        });
        rowEls.forEach((rw, ri) => rw.classList.toggle('is-active', ri === idx));
        centerTxt.textContent = m.value >= 1000 ? `₹${Math.round(m.value / 1000)}k` : fmtInr(m.value);
        centerSub.textContent = `${m.label.toUpperCase()} · ${pct}%`;
      };

      const layout = document.createElement('div');
      layout.className = 'analytics-mix-layout';
      const legend = document.createElement('div');
      legend.className = 'analytics-mix-legend';

      data.method_mix.forEach((m, idx) => {
        if (m.value) {
          const dash = Math.max(0, (m.value / total) * c - 2);
          const seg = el('circle', {
            cx: 68, cy: 68, r, fill: 'none', stroke: m.color, 'stroke-width': 15,
            'stroke-linecap': 'butt',
            'stroke-dasharray': `${dash} ${c - dash}`, 'stroke-dashoffset': -offset,
            transform: 'rotate(-90 68 68)', class: 'analytics-donut-seg',
          });
          seg.addEventListener('mouseenter', () => setActiveSlice(idx));
          seg.addEventListener('mouseleave', () => setActiveSlice(null));
          svg.appendChild(seg);
          segEls[idx] = seg;
          offset += (m.value / total) * c;
        }
        const pct = Math.round((m.value / total) * 100);
        const row = document.createElement('div');
        row.className = 'analytics-mix-row';
        row.innerHTML = `<span><i style="background:${m.color}"></i>${m.label}</span><strong>${fmtInr(m.value)} <small class="muted">(${pct}%)</small></strong>`;
        row.addEventListener('mouseenter', () => setActiveSlice(idx));
        row.addEventListener('mouseleave', () => setActiveSlice(null));
        legend.appendChild(row);
        rowEls[idx] = row;
      });
      svg.appendChild(centerTxt);
      svg.appendChild(centerSub);
      layout.appendChild(svg);
      layout.appendChild(legend);
      mixWrap.appendChild(layout);
    }
  }

  // 3. Attendance Trend Smooth Dual Area/Line Chart (EvilCharts bezier curves + draw-in + crosshair)
  const attWrap = document.getElementById('chart-att-trend');
  if (attWrap && Array.isArray(data.att_series) && data.att_series.some(d => d.student_pct !== null || d.staff_pct !== null)) {
    const series = data.att_series;
    const W = 520, H = 208, padL = 42, padR = 26, padT = 18, padB = 30;
    const plotW = W - padL - padR, plotH = H - padT - padB;
    const svg = el('svg', { viewBox: `0 0 ${W} ${H}`, class: 'analytics-svg', role: 'img', 'aria-label': 'Attendance trend chart' });
    const defs = el('defs');
    const ag = el('linearGradient', { id: 'attAreaGrad', x1: '0', y1: '0', x2: '0', y2: '1' });
    ag.appendChild(el('stop', { offset: '0%', 'stop-color': '#10b981', 'stop-opacity': '0.3' }));
    ag.appendChild(el('stop', { offset: '100%', 'stop-color': '#10b981', 'stop-opacity': '0.01' }));
    defs.appendChild(ag);
    const sg = el('linearGradient', { id: 'stfAreaGrad', x1: '0', y1: '0', x2: '0', y2: '1' });
    sg.appendChild(el('stop', { offset: '0%', 'stop-color': '#6366f1', 'stop-opacity': '0.16' }));
    sg.appendChild(el('stop', { offset: '100%', 'stop-color': '#6366f1', 'stop-opacity': '0.0' }));
    defs.appendChild(sg);
    svg.appendChild(defs);

    [0, 50, 100].forEach(pct => {
      const y = padT + plotH * (1 - pct / 100);
      svg.appendChild(el('line', { x1: padL, y1: y, x2: W - padR, y2: y, class: 'chart-grid' }));
      const txt = el('text', { x: padL - 6, y: y + 4, 'text-anchor': 'end', class: 'chart-axis-text' });
      txt.textContent = `${pct}%`;
      svg.appendChild(txt);
    });

    const stepX = series.length > 1 ? plotW / (series.length - 1) : 0;
    const ptsFor = key => series.map((pt, idx) => {
      if (pt[key] === null || pt[key] === undefined) return null;
      return {
        idx,
        x: series.length > 1 ? padL + idx * stepX : padL + plotW / 2,
        y: padT + plotH * (1 - pt[key] / 100),
      };
    }).filter(Boolean);

    const stuPts = ptsFor('student_pct');
    const stfPts = ptsFor('staff_pct');
    const yBase = padT + plotH;

    if (stfPts.length) {
      const stfSmooth = buildSmoothPath(stfPts);
      if (stfPts.length > 1) {
        svg.appendChild(el('path', { d: `${stfSmooth} L${stfPts[stfPts.length - 1].x.toFixed(1)},${yBase} L${stfPts[0].x.toFixed(1)},${yBase} Z`, fill: 'url(#stfAreaGrad)', class: 'cd-area-fade' }));
      }
      svg.appendChild(el('path', { d: stfSmooth, fill: 'none', stroke: '#6366f1', 'stroke-width': 2, 'stroke-dasharray': '5 4', 'stroke-linecap': 'round' }));
    }
    if (stuPts.length) {
      const stuSmooth = buildSmoothPath(stuPts);
      if (stuPts.length > 1) {
        svg.appendChild(el('path', { d: `${stuSmooth} L${stuPts[stuPts.length - 1].x.toFixed(1)},${yBase} L${stuPts[0].x.toFixed(1)},${yBase} Z`, fill: 'url(#attAreaGrad)', class: 'cd-area-fade' }));
      }
      const lineEl = el('path', { d: stuSmooth, fill: 'none', stroke: '#10b981', 'stroke-width': 2.6, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' });
      svg.appendChild(lineEl);
      if (!prefersReducedMotion && typeof lineEl.getTotalLength === 'function') {
        const len = lineEl.getTotalLength();
        lineEl.setAttribute('stroke-dasharray', String(len));
        lineEl.setAttribute('stroke-dashoffset', String(len));
        lineEl.classList.add('cd-line-draw');
      }
    }

    const crosshair = el('line', { x1: padL, y1: padT, x2: padL, y2: yBase, class: 'chart-crosshair' });
    const stuFocus = el('circle', { cx: 0, cy: 0, r: 5.5, fill: '#10b981', stroke: '#ffffff', 'stroke-width': 2, class: 'cd-focus-dot' });
    const stfFocus = el('circle', { cx: 0, cy: 0, r: 4.5, fill: '#6366f1', stroke: '#ffffff', 'stroke-width': 2, class: 'cd-focus-dot' });
    svg.appendChild(crosshair);

    const tip = attachTooltip(attWrap, series, d =>
      `<strong style="display:block;margin-bottom:4px;">${d.label}</strong>`
      + `<div class="tip-row"><span><i class="tip-dot" style="background:#10b981;"></i>Students</span><strong>${d.student_pct ?? '—'}%</strong></div>`
      + `<div class="tip-row"><span><i class="tip-dot" style="background:#6366f1;"></i>Staff</span><strong>${d.staff_pct ?? '—'}%</strong></div>`
      + `<div class="tip-row" style="margin-top:3px;padding-top:3px;border-top:1px solid var(--border);"><span class="muted">P ${d.present} · A ${d.absent}</span></div>`
    );

    const labelEvery = Math.max(1, Math.ceil(series.length / 6));
    series.forEach((d, idx) => {
      const x = series.length > 1 ? padL + idx * stepX : padL + plotW / 2;
      if (d.student_pct !== null) {
        svg.appendChild(el('circle', { cx: x, cy: padT + plotH * (1 - d.student_pct / 100), r: 2.8, fill: '#10b981', opacity: 0.72 }));
      }
      const isLast = idx === series.length - 1;
      const tooCloseToLast = !isLast && (series.length - 1 - idx) < Math.max(2, Math.floor(labelEvery / 2));
      if ((idx % labelEvery === 0 && !tooCloseToLast) || isLast) {
        const lbl = el('text', { x, y: H - 8, 'text-anchor': isLast ? 'end' : 'middle', class: 'chart-axis-text' });
        lbl.textContent = d.label;
        svg.appendChild(lbl);
      }
      const hitW = series.length > 1 ? Math.max(12, stepX) : plotW;
      const hit = el('rect', { x: x - hitW / 2, y: padT, width: hitW, height: plotH, fill: 'transparent', style: 'cursor:pointer' });
      hit.addEventListener('mousemove', e => {
        crosshair.setAttribute('x1', String(x));
        crosshair.setAttribute('x2', String(x));
        crosshair.classList.add('is-visible');
        if (d.student_pct !== null && d.student_pct !== undefined) {
          stuFocus.setAttribute('cx', String(x));
          stuFocus.setAttribute('cy', String(padT + plotH * (1 - d.student_pct / 100)));
          stuFocus.classList.add('is-visible');
        } else { stuFocus.classList.remove('is-visible'); }
        if (d.staff_pct !== null && d.staff_pct !== undefined) {
          stfFocus.setAttribute('cx', String(x));
          stfFocus.setAttribute('cy', String(padT + plotH * (1 - d.staff_pct / 100)));
          stfFocus.classList.add('is-visible');
        } else { stfFocus.classList.remove('is-visible'); }
        tip.show(idx, e.clientX, e.clientY);
      });
      hit.addEventListener('mouseleave', () => {
        crosshair.classList.remove('is-visible');
        stuFocus.classList.remove('is-visible');
        stfFocus.classList.remove('is-visible');
        tip.hide();
      });
      svg.appendChild(hit);
    });
    svg.appendChild(stuFocus);
    svg.appendChild(stfFocus);
    attWrap.appendChild(svg);
  } else if (attWrap) {
    attWrap.innerHTML = '<p class="muted">No attendance records marked in this period.</p>';
  }
}

// Auto-fill & live-preview batch fee, cycle, and due day on Add Student
(() => {
  const metaEl = document.getElementById('batch-fee-meta');
  const hintEl = document.getElementById('batch-fee-live-hint');
  if (!metaEl || !hintEl) return;
  let meta = {};
  try { meta = JSON.parse(metaEl.textContent || '{}'); } catch { return; }
  const feeInput = document.getElementById('id_standard_fee');
  const cycleSelect = document.getElementById('id_admission_fee_cycle');
  const dueDayInput = document.getElementById('id_fee_due_day');
  const batchBoxes = document.querySelectorAll('input[name="batches"]');
  if (!batchBoxes.length) return;

  const syncBatchHint = () => {
    const picked = Array.from(batchBoxes).filter(b => b.checked && meta[b.value]).map(b => meta[b.value]);
    if (!picked.length) {
      hintEl.hidden = true;
      hintEl.textContent = '';
      return;
    }
    const first = picked[0];
    hintEl.hidden = false;
    hintEl.textContent = `Batch default (${first.name}): ₹${first.fee} · ${first.cycle_label} · Due day ${first.due_day}`;
    if (feeInput) {
      if (first.cycle_val === 'selected_months') {
        if (feeInput.dataset.autofilled === '1') {
          feeInput.value = '';
          delete feeInput.dataset.autofilled;
        }
        feeInput.placeholder = `Batch plan ₹${first.fee} (leave blank, or enter discounted total)`;
      } else if (!feeInput.value || feeInput.dataset.autofilled === '1') {
        feeInput.value = first.fee;
        feeInput.dataset.autofilled = '1';
      }
    }
    if (dueDayInput && (!dueDayInput.value || dueDayInput.dataset.autofilled === '1')) {
      dueDayInput.value = String(first.due_day);
      dueDayInput.dataset.autofilled = '1';
    }
    if (cycleSelect && first.cycle_val && (cycleSelect.dataset.autofilled === '1' || !cycleSelect.dataset.userChanged)) {
      cycleSelect.value = first.cycle_val;
      cycleSelect.dataset.autofilled = '1';
    }
  };
  if (feeInput) feeInput.addEventListener('input', () => { delete feeInput.dataset.autofilled; });
  if (dueDayInput) dueDayInput.addEventListener('input', () => { delete dueDayInput.dataset.autofilled; });
  if (cycleSelect) cycleSelect.addEventListener('change', () => { cycleSelect.dataset.userChanged = '1'; delete cycleSelect.dataset.autofilled; });
  batchBoxes.forEach(b => b.addEventListener('change', syncBatchHint));
})();

// Desktop auto-focus for primary search bars on Collect, People, and Attendance
(() => {
  if (!window.matchMedia || !window.matchMedia('(pointer: fine)').matches) return;
  const active = document.activeElement;
  if (active && active !== document.body) return;
  const searchEl = document.querySelector('#student-search, #people-search, #attendance-search, form.filters input[type="search"]');
  if (searchEl && !searchEl.value) {
    searchEl.focus({ preventScroll: true });
  }
})();

// Register minimal PWA service worker for Android Chrome installability
if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js').catch(() => {});
  });
}

/* ==========================================================================
   CentreDesk UI v4 Interactive Enhancers
   (Bencho spotlight + count-up + tap pulse, Kobra Cmd/Ctrl+K palette)
   ========================================================================== */
(() => {
  const reduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  // 1. Bencho pointer-tracked radial spotlight (single passive delegated listener)
  if (!reduced && window.matchMedia && window.matchMedia('(pointer: fine)').matches) {
    const SPOT_SEL = '.app-tile, .fee-manage-card, .export-card, .stat, .fee-kpi-card, .batch-card';
    document.addEventListener('pointermove', (e) => {
      const target = e.target && e.target.closest ? e.target.closest(SPOT_SEL) : null;
      if (!target) return;
      const r = target.getBoundingClientRect();
      target.style.setProperty('--mx', `${e.clientX - r.left}px`);
      target.style.setProperty('--my', `${e.clientY - r.top}px`);
    }, { passive: true });
  }

  // 2. Bencho subtle KPI count-up animation (preserves ₹, %, commas, and <em> tags)
  if (!reduced) {
    const kpiNodes = document.querySelectorAll('.stat strong, .fee-kpi-value');
    kpiNodes.forEach((el) => {
      if (el.dataset.counted === '1') return;
      const raw = el.textContent.trim();
      const m = raw.match(/^(₹?\s*)([\d,]+(?:\.\d+)?)(.*)$/);
      if (!m) return;
      const prefix = m[1];
      const numStr = m[2].replace(/,/g, '');
      const suffix = m[3];
      const target = parseFloat(numStr);
      if (!isFinite(target) || target === 0 || target > 100000000) return;
      el.dataset.counted = '1';
      const hasDecimals = m[2].includes('.');
      const decimals = hasDecimals ? (m[2].split('.')[1] || '').length : 0;
      const usesCommas = m[2].includes(',');
      const dur = 520;
      const start = performance.now();
      const fmt = (val) => {
        const fixed = hasDecimals ? val.toFixed(decimals) : String(Math.round(val));
        if (!usesCommas) return fixed;
        const parts = fixed.split('.');
        parts[0] = Number(parts[0]).toLocaleString('en-IN');
        return parts.join('.');
      };
      const tick = (now) => {
        const t = Math.min(1, (now - start) / dur);
        const eased = 1 - Math.pow(1 - t, 3);
        el.textContent = `${prefix}${fmt(target * eased)}${suffix}`;
        if (t < 1) requestAnimationFrame(tick);
        else el.textContent = raw;
      };
      requestAnimationFrame(tick);
    });
  }

  // 3. Bencho tactile attendance pulse feedback on mark clicks
  document.addEventListener('click', (e) => {
    const btn = e.target && e.target.closest ? e.target.closest('.attendance-person button, .quick-grid-cell, [data-mark-status]') : null;
    if (!btn) return;
    const row = btn.closest('.attendance-person, .quick-grid-cell') || btn;
    const label = (btn.dataset.status || btn.dataset.markStatus || btn.textContent || '').toLowerCase();
    const cls = label.includes('absent') ? 'just-marked-absent' : label.includes('present') ? 'just-marked-present' : '';
    if (!cls) return;
    row.classList.remove('just-marked-present', 'just-marked-absent');
    void row.offsetWidth;
    row.classList.add(cls);
  }, { passive: true });

  // 4. Kobra Cmd/Ctrl + K Quick Jump Command Palette
  const routesEl = document.getElementById('cd-cmd-routes');
  if (!routesEl) return;
  let routes = [];
  try { routes = JSON.parse(routesEl.textContent || '[]'); } catch { return; }
  if (!Array.isArray(routes) || !routes.length) return;

  const backdrop = document.createElement('div');
  backdrop.className = 'cd-cmd-backdrop';
  backdrop.hidden = true;
  backdrop.setAttribute('role', 'dialog');
  backdrop.setAttribute('aria-modal', 'true');
  backdrop.setAttribute('aria-label', 'Quick jump');
  backdrop.innerHTML = `
    <div class="cd-cmd-dialog">
      <div class="cd-cmd-head">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/></svg>
        <input type="text" class="cd-cmd-input" placeholder="Jump to any page or action…" autocomplete="off" spellcheck="false">
        <span class="cd-cmd-esc">ESC</span>
      </div>
      <div class="cd-cmd-list" role="listbox"></div>
      <div class="cd-cmd-foot">
        <span>↑↓ Navigate · Enter Open</span>
        <span>CentreDesk Quick Jump</span>
      </div>
    </div>
  `;
  document.body.appendChild(backdrop);

  const input = backdrop.querySelector('.cd-cmd-input');
  const list = backdrop.querySelector('.cd-cmd-list');
  let activeIdx = 0;
  let filtered = routes.slice();

  const renderList = () => {
    list.innerHTML = '';
    if (!filtered.length) {
      list.innerHTML = '<div class="cd-cmd-empty">No matching pages found.</div>';
      return;
    }
    filtered.forEach((item, idx) => {
      const a = document.createElement('a');
      a.className = `cd-cmd-item${idx === activeIdx ? ' is-active' : ''}`;
      a.href = item.url;
      a.setAttribute('role', 'option');
      a.setAttribute('aria-selected', String(idx === activeIdx));
      a.innerHTML = `<span>${item.label}</span><small>${item.hint || ''}</small>`;
      a.addEventListener('mouseenter', () => {
        activeIdx = idx;
        list.querySelectorAll('.cd-cmd-item').forEach((el, i) => {
          el.classList.toggle('is-active', i === idx);
          el.setAttribute('aria-selected', String(i === idx));
        });
      });
      list.appendChild(a);
    });
  };

  const openCmd = () => {
    backdrop.hidden = false;
    input.value = '';
    filtered = routes.slice();
    activeIdx = 0;
    renderList();
    requestAnimationFrame(() => input.focus());
  };
  const closeCmd = () => { backdrop.hidden = true; };

  input.addEventListener('input', () => {
    const q = input.value.trim().toLowerCase();
    filtered = q ? routes.filter(r => (`${r.label} ${r.hint || ''}`).toLowerCase().includes(q)) : routes.slice();
    activeIdx = 0;
    renderList();
  });

  input.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { e.preventDefault(); closeCmd(); return; }
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      if (filtered.length) { activeIdx = (activeIdx + 1) % filtered.length; renderList(); }
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      if (filtered.length) { activeIdx = (activeIdx - 1 + filtered.length) % filtered.length; renderList(); }
    } else if (e.key === 'Enter' && filtered[activeIdx]) {
      e.preventDefault();
      window.location.href = filtered[activeIdx].url;
    }
  });

  backdrop.addEventListener('click', (e) => { if (e.target === backdrop) closeCmd(); });
  document.addEventListener('click', (e) => {
    const trigger = e.target && e.target.closest ? e.target.closest('[data-cmd-open]') : null;
    if (trigger) { e.preventDefault(); openCmd(); }
  });
  document.addEventListener('keydown', (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      if (backdrop.hidden) openCmd();
      else closeCmd();
    } else if (e.key === 'Escape' && !backdrop.hidden) {
      closeCmd();
    }
  });
})();

// Team & Access: Existing teacher auto-fill + role preset permission sync
(() => {
  const staffMetaEl = document.getElementById('team-staff-meta');
  const roleDefaultsEl = document.getElementById('team-role-defaults');
  if (!staffMetaEl || !roleDefaultsEl) return;
  let staffMeta = {};
  let roleDefaults = {};
  try { staffMeta = JSON.parse(staffMetaEl.textContent || '{}'); } catch {}
  try { roleDefaults = JSON.parse(roleDefaultsEl.textContent || '{}'); } catch {}

  const existingSelect = document.getElementById('id_existing_person');
  const nameInput = document.getElementById('id_full_name');
  const emailInput = document.getElementById('id_email');
  const phoneInput = document.getElementById('id_phone');
  const usernameInput = document.getElementById('id_username');
  const createProfileCb = document.getElementById('id_create_staff_profile');
  const createProfileWrap = document.getElementById('create-staff-profile-wrap');
  const roleSelect = document.getElementById('id_role');
  const createCustomCb = document.getElementById('id_use_custom_permissions');

  if (existingSelect) {
    existingSelect.addEventListener('change', () => {
      const info = staffMeta[existingSelect.value];
      if (!info) {
        if (createProfileWrap) createProfileWrap.hidden = false;
        return;
      }
      if (nameInput) nameInput.value = info.name || '';
      if (emailInput && info.email) emailInput.value = info.email;
      if (phoneInput && info.phone) phoneInput.value = info.phone;
      if (usernameInput && !usernameInput.value) usernameInput.value = info.suggested_username || '';
      if (createProfileCb) createProfileCb.checked = false;
      if (createProfileWrap) createProfileWrap.hidden = true;
      if (roleSelect && info.kind === 'teacher') {
        roleSelect.value = 'teacher';
        roleSelect.dispatchEvent(new Event('change'));
      }
    });
  }

  const syncRoleCheckboxes = (roleKey, checkboxes) => {
    const defaults = new Set(roleDefaults[roleKey] || []);
    checkboxes.forEach(cb => { cb.checked = defaults.has(cb.value); });
  };

  if (roleSelect) {
    const createCbs = [...document.querySelectorAll('[data-create-perm]')];
    roleSelect.addEventListener('change', () => {
      if (createCustomCb && createCustomCb.checked) return;
      syncRoleCheckboxes(roleSelect.value, createCbs);
    });
    createCbs.forEach(cb => cb.addEventListener('change', () => {
      if (createCustomCb) createCustomCb.checked = true;
    }));
  }

  document.querySelectorAll('[data-role-preset-select]').forEach(sel => {
    const pk = sel.dataset.rolePresetSelect;
    const customToggle = document.querySelector(`[data-custom-toggle="${pk}"]`);
    const group = document.querySelector(`[data-perm-group="${pk}"]`);
    if (!group) return;
    const cbs = [...group.querySelectorAll('input[type="checkbox"]')];
    sel.addEventListener('change', () => {
      if (customToggle && customToggle.checked) return;
      syncRoleCheckboxes(sel.value, cbs);
    });
    cbs.forEach(cb => cb.addEventListener('change', () => {
      if (customToggle) customToggle.checked = true;
    }));
  });

  // Search & role filter on Workspace logins list
  const teamSearch = document.getElementById('team-search');
  const teamRoleFilter = document.getElementById('team-role-filter');
  const teamCards = [...document.querySelectorAll('[data-team-card]')];
  const filterTeamCards = () => {
    const q = (teamSearch?.value || '').trim().toLowerCase();
    const role = teamRoleFilter?.value || '';
    teamCards.forEach(card => {
      const okRole = !role || card.dataset.role === role;
      const okSearch = !q || (card.dataset.search || '').includes(q);
      card.hidden = !(okRole && okSearch);
    });
  };
  teamSearch?.addEventListener('input', filterTeamCards);
  teamRoleFilter?.addEventListener('change', filterTeamCards);

  // 1-tap strong password generator for Add one person
  const genBtn = document.getElementById('team-gen-pw-btn');
  if (genBtn) {
    genBtn.addEventListener('click', () => {
      const pw1 = document.getElementById('id_password1');
      const pw2 = document.getElementById('id_password2');
      const chars = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789!@#';
      let pw = '';
      for (let i = 0; i < 12; i++) pw += chars[Math.floor(Math.random() * chars.length)];
      if (pw1) { pw1.type = 'text'; pw1.value = pw; }
      if (pw2) { pw2.type = 'text'; pw2.value = pw; }
    });
  }

  // Copy login details button on credentials banner
  document.addEventListener('click', (e) => {
    const copyBtn = e.target.closest('[data-copy-text]');
    if (!copyBtn) return;
    const text = copyBtn.dataset.copyText || '';
    if (!text) return;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(() => {
        const orig = copyBtn.textContent;
        copyBtn.textContent = 'Copied ✓';
        setTimeout(() => { copyBtn.textContent = orig; }, 1800);
      }).catch(() => {});
    }
  });

  // Bulk select-all & mobile checkbox sync
  const selectAllBtn = document.getElementById('bulk-select-all-btn');
  if (selectAllBtn) {
    selectAllBtn.addEventListener('click', () => {
      const boxes = [...document.querySelectorAll('.bulk-staff-check')];
      const allChecked = boxes.every(b => b.checked);
      boxes.forEach(b => { b.checked = !allChecked; });
      document.querySelectorAll('.bulk-staff-check-mobile').forEach(b => { b.checked = !allChecked; });
    });
  }
  document.querySelectorAll('.bulk-staff-check-mobile').forEach(mcb => {
    mcb.addEventListener('change', () => {
      const desk = document.querySelector(`.bulk-staff-check[value="${mcb.dataset.syncTarget}"]`);
      if (desk) desk.checked = mcb.checked;
    });
  });
})();

// Selected-months & custom-installments interactive builder (Batch & Student Fee Plan)
(() => {
  const builders = [...document.querySelectorAll('[data-installment-builder]')];
  if (!builders.length) return;
  const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const fmtMonth = (ym) => {
    const parts = (ym || '').split('-');
    if (parts.length < 2) return ym;
    const yr = parseInt(parts[0], 10);
    const mo = parseInt(parts[1], 10);
    return `${MONTHS[(mo - 1 + 12) % 12]} ${yr}`;
  };
  const upcomingMonths = (count) => {
    const now = new Date();
    let yr = now.getFullYear();
    let mo = now.getMonth() + 1;
    const out = [];
    for (let i = 0; i < count; i++) {
      out.push(`${yr}-${String(mo).padStart(2, '0')}`);
      mo += 1;
      if (mo > 12) { mo = 1; yr += 1; }
    }
    return out;
  };
  const fieldWrap = (el) => el ? el.closest('.field, .checkbox-field') : null;

  builders.forEach(root => {
    const modeSelect = document.getElementById(root.dataset.modeSelect);
    const jsonInput = document.getElementById(root.dataset.jsonInput);
    const dueInput = document.getElementById(root.dataset.defaultDue);
    const totalInput = document.getElementById(root.dataset.totalInput);
    const modeTarget = root.dataset.modeValue || 'selected_months';
    if (!modeSelect || !jsonInput) return;

    // Place builder right after the billing fields for clean reading flow
    const anchorWrap = fieldWrap(dueInput) || fieldWrap(modeSelect);
    if (anchorWrap && anchorWrap.parentNode) {
      anchorWrap.insertAdjacentElement('afterend', root);
    }

    const targetEl = root.querySelector('[data-ib-target]');
    const splitBtn = root.querySelector('[data-ib-split]');
    const preset6Btn = root.querySelector('[data-ib-preset6]');
    const clearBtn = root.querySelector('[data-ib-clear]');
    const chipsEl = root.querySelector('[data-ib-chips]');
    const rowsEl = root.querySelector('[data-ib-rows]');
    const emptyEl = root.querySelector('[data-ib-empty]');
    const summaryEl = root.querySelector('[data-ib-summary]');
    const pickerEl = root.querySelector('[data-ib-month-picker]');
    const addMonthBtn = root.querySelector('[data-ib-add-month]');

    let items = [];
    try {
      const parsed = JSON.parse(jsonInput.value || '[]');
      if (Array.isArray(parsed)) {
        items = parsed.map(x => ({
          month: String(x.month || '').slice(0, 7),
          amount: x.amount !== undefined && x.amount !== null ? String(x.amount) : '',
          due_day: x.due_day !== undefined && x.due_day !== null ? String(x.due_day) : '',
          label: String(x.label || ''),
        })).filter(x => /^\d{4}-\d{2}$/.test(x.month));
      }
    } catch { items = []; }

    const applySplit = () => {
      if (!items.length) return;
      const totalVal = parseFloat(targetEl?.value || '');
      if (!totalVal || totalVal <= 0) return;
      const count = items.length;
      const base = Math.floor((totalVal * 100) / count);
      const rem = Math.round(totalVal * 100) - base * count;
      items.forEach((it, idx) => {
        const cents = base + (idx === count - 1 ? rem : 0);
        it.amount = (cents / 100).toFixed(2).replace(/\.00$/, '');
      });
    };

    const syncOutputs = () => {
      items.sort((a, b) => a.month.localeCompare(b.month));
      jsonInput.value = JSON.stringify(items);
      const sum = items.reduce((acc, it) => acc + (parseFloat(it.amount) > 0 ? parseFloat(it.amount) : 0), 0);
      if (summaryEl) {
        const formatted = sum.toLocaleString('en-IN', { maximumFractionDigits: 2 });
        summaryEl.textContent = `${items.length} month${items.length === 1 ? '' : 's'} · ₹${formatted}`;
      }
      if (modeSelect.value === modeTarget && totalInput && sum > 0) {
        totalInput.value = sum.toFixed(2);
      }
      if (emptyEl) emptyEl.hidden = items.length > 0;
    };

    const renderChips = () => {
      if (!chipsEl) return;
      const selectedMap = new Map(items.map(it => [it.month, it]));
      const baseMonths = upcomingMonths(12);
      items.forEach(it => { if (!baseMonths.includes(it.month)) baseMonths.push(it.month); });
      baseMonths.sort();
      chipsEl.innerHTML = '';
      baseMonths.forEach(ym => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = `installment-chip${selectedMap.has(ym) ? ' active' : ''}`;
        btn.textContent = fmtMonth(ym);
        btn.setAttribute('aria-pressed', String(selectedMap.has(ym)));
        btn.addEventListener('click', () => {
          const existingIdx = items.findIndex(x => x.month === ym);
          if (existingIdx >= 0) {
            items.splice(existingIdx, 1);
          } else {
            const firstAmt = items.find(x => parseFloat(x.amount) > 0)?.amount || '';
            items.push({ month: ym, amount: firstAmt, due_day: '', label: '' });
          }
          render();
        });
        chipsEl.appendChild(btn);
      });
    };

    const renderRows = () => {
      if (!rowsEl) return;
      rowsEl.innerHTML = '';
      const defDue = dueInput?.value || '1';
      items.forEach((it, idx) => {
        const row = document.createElement('div');
        row.className = 'installment-row';
        row.innerHTML = `
          <span class="installment-month-pill">${fmtMonth(it.month)}</span>
          <label class="installment-amt-wrap">
            <span>Amount (₹)</span>
            <input type="number" step="0.01" min="1" required value="${it.amount}" placeholder="Amount ₹">
          </label>
          <label class="installment-due-wrap">
            <span>Due day</span>
            <input type="number" min="1" max="28" value="${it.due_day}" placeholder="${defDue}">
          </label>
          <button type="button" class="button secondary sm installment-remove-btn" aria-label="Remove ${fmtMonth(it.month)}">×</button>
        `;
        const [amtInp, ddInp] = row.querySelectorAll('input');
        amtInp.addEventListener('input', () => {
          items[idx].amount = amtInp.value;
          syncOutputs();
        });
        ddInp.addEventListener('input', () => {
          items[idx].due_day = ddInp.value;
          syncOutputs();
        });
        row.querySelector('.installment-remove-btn').addEventListener('click', () => {
          items.splice(idx, 1);
          render();
        });
        rowsEl.appendChild(row);
      });
    };

    const render = () => {
      syncOutputs();
      renderChips();
      renderRows();
    };

    const syncVisibility = () => {
      const mode = modeSelect.value || 'none';
      const isSelected = mode === modeTarget;
      const isNone = mode === 'none';
      root.hidden = !isSelected;

      // Batch form vs Student fee plan form controls
      const totalWrap = fieldWrap(totalInput);
      const dueWrap = fieldWrap(dueInput);
      const intervalWrap = fieldWrap(document.getElementById('id_interval_months'));
      const startsWrap = fieldWrap(document.getElementById('id_starts_on'));
      const applyWrap = fieldWrap(document.getElementById('id_apply_to_enrolled'));

      if (totalWrap) totalWrap.hidden = isSelected || isNone;
      if (dueWrap) dueWrap.hidden = isNone;
      if (intervalWrap) intervalWrap.hidden = isSelected;
      if (startsWrap) startsWrap.hidden = isSelected;
      if (applyWrap) applyWrap.hidden = isNone;

      if (isSelected) {
        if (!targetEl.value && totalInput && parseFloat(totalInput.value) > 0) {
          targetEl.value = totalInput.value;
        }
        render();
      }
    };

    if (splitBtn) {
      splitBtn.addEventListener('click', () => {
        if (!items.length) {
          upcomingMonths(6).forEach(ym => items.push({ month: ym, amount: '', due_day: '', label: '' }));
        }
        applySplit();
        render();
      });
    }
    if (preset6Btn) {
      preset6Btn.addEventListener('click', () => {
        const next6 = upcomingMonths(6);
        next6.forEach(ym => {
          if (!items.some(x => x.month === ym)) {
            items.push({ month: ym, amount: '', due_day: '', label: '' });
          }
        });
        if (targetEl && parseFloat(targetEl.value) > 0) applySplit();
        render();
      });
    }
    if (clearBtn) {
      clearBtn.addEventListener('click', () => {
        items = [];
        render();
      });
    }
    if (addMonthBtn && pickerEl) {
      addMonthBtn.addEventListener('click', () => {
        const ym = (pickerEl.value || '').trim().slice(0, 7);
        if (!/^\d{4}-\d{2}$/.test(ym)) return;
        if (!items.some(x => x.month === ym)) {
          const firstAmt = items.find(x => parseFloat(x.amount) > 0)?.amount || '';
          items.push({ month: ym, amount: firstAmt, due_day: '', label: '' });
        }
        pickerEl.value = '';
        render();
      });
    }
    if (dueInput) dueInput.addEventListener('input', renderRows);
    const parentForm = root.closest('form');
    if (parentForm) {
      parentForm.addEventListener('submit', () => {
        if (modeSelect.value === modeTarget) syncOutputs();
      });
    }
    modeSelect.addEventListener('change', syncVisibility);
    syncVisibility();
  });
})();
