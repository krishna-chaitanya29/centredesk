(() => {
  try {
    const saved = localStorage.getItem('centredesk-theme');
    const systemDark = window.matchMedia('(prefers-color-scheme: dark)').matches;
    document.documentElement.dataset.theme = saved === 'dark' || saved === 'light'
      ? saved : systemDark ? 'dark' : 'light';
  } catch {
    document.documentElement.dataset.theme = 'light';
  }
})();
