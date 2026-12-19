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
document.querySelectorAll('.mobile-account-menu, .topbar-more-menu, .standalone-account-menu').forEach(menu => {
  document.addEventListener('click', event => {
    if (menu.open && !menu.contains(event.target)) menu.open = false;
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && menu.open) {
      menu.open = false;
      menu.querySelector('summary')?.focus();
    }
  });
});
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
  const defaultFee = `Hi {name} ({code}), gentle reminder from ${instituteName}: your pending fee balance is INR {amount} (due {due_date}). View & pay here: {portal_url}`;

  const updatePreview = () => {
    if (!previewEl || !msgInput) return;
    const raw = msgInput.value.trim() || defaultAnnounce;
    const sample = raw
      .replace(/\{name\}/g, 'Aarav Sharma')
      .replace(/\{code\}/g, 'CD001')
      .replace(/\{institute\}/g, instituteName)
      .replace(/\{amount\}/g, '2,500.00')
      .replace(/\{due_date\}/g, '15 Dec 2026')
      .replace(/\{portal_url\}/g, 'https://centerdeskapp.duckdns.org/pay/...');
    previewEl.textContent = sample;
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
      if (msgInput) {
        const val = msgInput.value.trim();
        if (radio.value === 'fee_due' && (!val || val === defaultAnnounce.trim())) {
          msgInput.value = defaultFee;
        } else if (radio.value !== 'fee_due' && (!val || val === defaultFee.trim())) {
          msgInput.value = defaultAnnounce;
        }
        updatePreview();
      }
    });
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
  qcMethod?.addEventListener('change', syncQcRefVisibility);

  document.addEventListener('click', e => {
    const stuBtn = e.target.closest('[data-student-collect]');
    if (stuBtn) {
      if (qcAction) qcAction.value = 'collect_student';
      if (qcStudentId) qcStudentId.value = stuBtn.dataset.studentId || '';
      if (qcInvoiceId) qcInvoiceId.value = '';
      if (qcIdemKey) qcIdemKey.value = (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()));
      if (qcSubtitle) qcSubtitle.textContent = `${stuBtn.dataset.studentName || ''} · ${stuBtn.dataset.monthsSummary || 'Auto-applied oldest dues first'}`;
      if (qcAmount) {
        qcAmount.value = stuBtn.dataset.balance || '';
        qcAmount.max = stuBtn.dataset.balance || '';
      }
      if (qcMethod) qcMethod.value = 'cash';
      if (qcRef) qcRef.value = '';
      syncQcRefVisibility();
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
    if (qcAmount) {
      qcAmount.value = trigger.dataset.balance || '';
      qcAmount.max = trigger.dataset.balance || '';
    }
    if (qcMethod) qcMethod.value = 'cash';
    if (qcRef) qcRef.value = '';
    syncQcRefVisibility();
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
      const matchesS = activeStatus === 'all' || el.dataset.writable === activeStatus;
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
        const x = Math.min(rect.width - 150, Math.max(8, clientX - rect.left + 10));
        const y = Math.max(6, clientY - rect.top - 48);
        tip.style.left = `${x}px`;
        tip.style.top = `${y}px`;
      },
      hide() { tip.hidden = true; },
    };
  };

  // 0. Today's Attendance Radial Gauge
  const gaugeWrap = document.getElementById('chart-att-gauge');
  if (gaugeWrap) {
    const pct = Math.max(0, Math.min(100, Number(data.att_percent) || 0));
    const r = 54, c = 2 * Math.PI * r;
    const dash = (pct / 100) * c;
    const svg = el('svg', { viewBox: '0 0 140 140', class: 'att-gauge-svg', role: 'img', 'aria-label': `Today attendance ${pct}%` });
    const defs = el('defs');
    const grad = el('linearGradient', { id: 'attGaugeGrad', x1: '0%', y1: '0%', x2: '100%', y2: '100%' });
    grad.appendChild(el('stop', { offset: '0%', 'stop-color': '#10b981' }));
    grad.appendChild(el('stop', { offset: '100%', 'stop-color': '#34d399' }));
    defs.appendChild(grad);
    svg.appendChild(defs);
    svg.appendChild(el('circle', { cx: 70, cy: 70, r, fill: 'none', stroke: 'var(--surface-subtle)', 'stroke-width': 13 }));
    if (pct > 0) {
      svg.appendChild(el('circle', {
        cx: 70, cy: 70, r, fill: 'none', stroke: 'url(#attGaugeGrad)', 'stroke-width': 13,
        'stroke-linecap': 'round', 'stroke-dasharray': `${dash} ${c - dash}`,
        transform: 'rotate(-90 70 70)',
      }));
    }
    const big = el('text', { x: 70, y: 72, 'text-anchor': 'middle', class: 'att-gauge-num' });
    big.textContent = `${pct}%`;
    const sub = el('text', { x: 70, y: 90, 'text-anchor': 'middle', class: 'att-gauge-sub' });
    sub.textContent = 'PRESENT';
    svg.appendChild(big);
    svg.appendChild(sub);
    gaugeWrap.appendChild(svg);
  }

  // 1. Collections vs. Billed Bar Chart
  const feeWrap = document.getElementById('chart-fee-trend');
  if (feeWrap && Array.isArray(data.fee_series) && data.fee_series.length) {
    const series = data.fee_series;
    const maxVal = Math.max(100, ...series.map(d => Math.max(d.collected || 0, d.billed || 0)));
    const W = 680, H = 220, padL = 54, padR = 26, padT = 16, padB = 34;
    const plotW = W - padL - padR, plotH = H - padT - padB;
    const svg = el('svg', { viewBox: `0 0 ${W} ${H}`, class: 'analytics-svg', role: 'img', 'aria-label': 'Collections versus billed chart' });

    for (let g = 0; g <= 3; g++) {
      const y = padT + (plotH * g) / 3;
      const val = maxVal * (1 - g / 3);
      svg.appendChild(el('line', { x1: padL, y1: y, x2: W - padR, y2: y, class: 'chart-grid' }));
      const txt = el('text', { x: padL - 8, y: y + 4, 'text-anchor': 'end', class: 'chart-axis-text' });
      txt.textContent = val >= 1000 ? `₹${Math.round(val / 1000)}k` : `₹${Math.round(val)}`;
      svg.appendChild(txt);
    }

    const tip = attachTooltip(feeWrap, series, d => `<strong>${d.label}</strong><span>Collected: ${fmtInr(d.collected)}</span><span>Billed: ${fmtInr(d.billed)}</span>`);
    const slotW = plotW / series.length;
    const barW = Math.max(3, Math.min(18, slotW * 0.34));
    const labelEvery = Math.max(1, Math.ceil(series.length / 8));

    series.forEach((d, idx) => {
      const cx = padL + slotW * idx + slotW / 2;
      const hB = Math.max(0, (d.billed / maxVal) * plotH);
      const hC = Math.max(0, (d.collected / maxVal) * plotH);
      if (hB > 0) svg.appendChild(el('rect', { x: cx - barW - 1, y: padT + plotH - hB, width: barW, height: hB, rx: 3, fill: '#6366f1', opacity: 0.78 }));
      if (hC > 0) svg.appendChild(el('rect', { x: cx + 1, y: padT + plotH - hC, width: barW, height: hC, rx: 3, fill: '#10b981' }));
      const isLast = idx === series.length - 1;
      const tooCloseToLast = !isLast && (series.length - 1 - idx) < Math.max(2, Math.floor(labelEvery / 2));
      if ((idx % labelEvery === 0 && !tooCloseToLast) || isLast) {
        const lbl = el('text', { x: cx, y: H - 10, 'text-anchor': isLast ? 'end' : 'middle', class: 'chart-axis-text' });
        lbl.textContent = d.label;
        svg.appendChild(lbl);
      }
      const hit = el('rect', { x: padL + slotW * idx, y: padT, width: slotW, height: plotH, fill: 'transparent', style: 'cursor:pointer' });
      hit.addEventListener('mousemove', e => tip.show(idx, e.clientX, e.clientY));
      hit.addEventListener('mouseleave', () => tip.hide());
      svg.appendChild(hit);
    });
    feeWrap.appendChild(svg);
  } else if (feeWrap) {
    feeWrap.innerHTML = '<p class="muted">No fee activity in this period.</p>';
  }

  // 2. Payment Method Mix Donut / Breakdown
  const mixWrap = document.getElementById('chart-payment-mix');
  if (mixWrap && Array.isArray(data.method_mix)) {
    const total = data.method_mix.reduce((s, m) => s + (m.value || 0), 0);
    if (total <= 0) {
      mixWrap.innerHTML = '<p class="muted">No confirmed payments recorded in this period.</p>';
    } else {
      const r = 46, c = 2 * Math.PI * r;
      let offset = 0;
      const svg = el('svg', { viewBox: '0 0 130 130', class: 'analytics-donut', role: 'img', 'aria-label': 'Payment method mix' });
      svg.appendChild(el('circle', { cx: 65, cy: 65, r, fill: 'none', stroke: 'var(--border)', 'stroke-width': 16 }));
      data.method_mix.forEach(m => {
        if (!m.value) return;
        const dash = (m.value / total) * c;
        const seg = el('circle', {
          cx: 65, cy: 65, r, fill: 'none', stroke: m.color, 'stroke-width': 16,
          'stroke-dasharray': `${dash} ${c - dash}`, 'stroke-dashoffset': -offset,
          transform: 'rotate(-90 65 65)',
        });
        svg.appendChild(seg);
        offset += dash;
      });
      const centerTxt = el('text', { x: 65, y: 69, 'text-anchor': 'middle', class: 'chart-donut-center' });
      centerTxt.textContent = total >= 1000 ? `₹${Math.round(total / 1000)}k` : fmtInr(total);
      svg.appendChild(centerTxt);

      const layout = document.createElement('div');
      layout.className = 'analytics-mix-layout';
      layout.appendChild(svg);
      const legend = document.createElement('div');
      legend.className = 'analytics-mix-legend';
      data.method_mix.forEach(m => {
        const pct = Math.round((m.value / total) * 100);
        const row = document.createElement('div');
        row.className = 'analytics-mix-row';
        row.innerHTML = `<span><i style="background:${m.color}"></i>${m.label}</span><strong>${fmtInr(m.value)} <small class="muted">(${pct}%)</small></strong>`;
        legend.appendChild(row);
      });
      layout.appendChild(legend);
      mixWrap.appendChild(layout);
    }
  }

  // 3. Attendance Trend Dual Line Chart
  const attWrap = document.getElementById('chart-att-trend');
  if (attWrap && Array.isArray(data.att_series) && data.att_series.some(d => d.student_pct !== null || d.staff_pct !== null)) {
    const series = data.att_series;
    const W = 520, H = 200, padL = 40, padR = 26, padT = 16, padB = 30;
    const plotW = W - padL - padR, plotH = H - padT - padB;
    const svg = el('svg', { viewBox: `0 0 ${W} ${H}`, class: 'analytics-svg', role: 'img', 'aria-label': 'Attendance trend chart' });
    [0, 50, 100].forEach(pct => {
      const y = padT + plotH * (1 - pct / 100);
      svg.appendChild(el('line', { x1: padL, y1: y, x2: W - padR, y2: y, class: 'chart-grid' }));
      const txt = el('text', { x: padL - 6, y: y + 4, 'text-anchor': 'end', class: 'chart-axis-text' });
      txt.textContent = `${pct}%`;
      svg.appendChild(txt);
    });

    const tip = attachTooltip(attWrap, series, d => `<strong>${d.label}</strong><span>Students: ${d.student_pct ?? '—'}%</span><span>Staff: ${d.staff_pct ?? '—'}%</span><span>Present ${d.present} · Absent ${d.absent}</span>`);
    const stepX = series.length > 1 ? plotW / (series.length - 1) : 0;
    const buildPath = key => {
      let dStr = '';
      series.forEach((pt, idx) => {
        if (pt[key] === null || pt[key] === undefined) return;
        const x = series.length > 1 ? padL + idx * stepX : padL + plotW / 2;
        const y = padT + plotH * (1 - pt[key] / 100);
        dStr += `${dStr ? 'L' : 'M'}${x.toFixed(1)},${y.toFixed(1)} `;
      });
      return dStr;
    };
    const stuPath = buildPath('student_pct');
    const stfPath = buildPath('staff_pct');
    if (stuPath) {
      const firstIdx = series.findIndex(pt => pt.student_pct !== null && pt.student_pct !== undefined);
      let lastIdx = -1;
      for (let i = series.length - 1; i >= 0; i--) { if (series[i].student_pct !== null && series[i].student_pct !== undefined) { lastIdx = i; break; } }
      if (firstIdx >= 0 && lastIdx > firstIdx) {
        const xFirst = padL + firstIdx * stepX;
        const xLast = padL + lastIdx * stepX;
        const yBase = padT + plotH;
        const defs = el('defs');
        const ag = el('linearGradient', { id: 'attAreaGrad', x1: '0', y1: '0', x2: '0', y2: '1' });
        ag.appendChild(el('stop', { offset: '0%', 'stop-color': '#10b981', 'stop-opacity': '0.26' }));
        ag.appendChild(el('stop', { offset: '100%', 'stop-color': '#10b981', 'stop-opacity': '0.02' }));
        defs.appendChild(ag);
        svg.appendChild(defs);
        svg.appendChild(el('path', { d: `${stuPath} L${xLast.toFixed(1)},${yBase} L${xFirst.toFixed(1)},${yBase} Z`, fill: 'url(#attAreaGrad)' }));
      }
      svg.appendChild(el('path', { d: stuPath, fill: 'none', stroke: '#10b981', 'stroke-width': 2.6, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }));
    }
    if (stfPath) svg.appendChild(el('path', { d: stfPath, fill: 'none', stroke: '#6366f1', 'stroke-width': 2.2, 'stroke-dasharray': '5 4', 'stroke-linecap': 'round' }));

    const labelEvery = Math.max(1, Math.ceil(series.length / 6));
    series.forEach((d, idx) => {
      const x = series.length > 1 ? padL + idx * stepX : padL + plotW / 2;
      if (d.student_pct !== null) {
        svg.appendChild(el('circle', { cx: x, cy: padT + plotH * (1 - d.student_pct / 100), r: 3.5, fill: '#10b981' }));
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
      hit.addEventListener('mousemove', e => tip.show(idx, e.clientX, e.clientY));
      hit.addEventListener('mouseleave', () => tip.hide());
      svg.appendChild(hit);
    });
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
    if (feeInput && (!feeInput.value || feeInput.dataset.autofilled === '1')) {
      feeInput.value = first.fee;
      feeInput.dataset.autofilled = '1';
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
