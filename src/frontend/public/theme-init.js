// Apply theme immediately before first paint to prevent flash.
// This runs as a blocking script before the app bundle loads. Keep the storage keys,
// allowed values and colors in sync with src/utils/themePreference.ts and styles.css.
(function () {
  function pick(value, allowed, fallback) {
    return allowed.indexOf(value) >= 0 ? value : fallback;
  }

  var theme = pick(
    localStorage.getItem('preferred-theme') || 'auto',
    ['auto', 'light', 'sepia', 'dark', 'oled', 'midnight', 'dracula'],
    'auto',
  );

  var prefersDark = window.matchMedia('(prefers-color-scheme: dark)').matches;
  var effective = theme === 'auto' ? (prefersDark ? 'dark' : 'light') : theme;

  var palettes = {
    light: { bg: '#f8f8f8', fg: '#333' },
    sepia: { bg: '#e8ddcc', fg: '#342c24' },
    dark: { bg: '#121212', fg: '#fff' },
    oled: { bg: '#000000', fg: '#f2f2f2' },
    midnight: { bg: '#070b1e', fg: '#eceffb' },
    dracula: { bg: '#282a36', fg: '#f8f8f2' },
  };
  var colors = palettes[effective] || palettes.light;

  document.documentElement.setAttribute('data-theme', effective);
  document.documentElement.style.colorScheme =
    effective === 'dark' ||
    effective === 'oled' ||
    effective === 'midnight' ||
    effective === 'dracula'
      ? 'dark'
      : 'light';

  var metas = document.querySelectorAll
    ? document.querySelectorAll('meta[name="theme-color"]')
    : [document.querySelector('meta[name="theme-color"]')];
  for (var i = 0; i < metas.length; i += 1) {
    if (metas[i]) {
      metas[i].setAttribute('content', colors.bg);
    }
  }

  var s = document.createElement('style');
  s.id = 'theme-init';
  s.textContent = 'html,body,#root{background:' + colors.bg + ';color:' + colors.fg + '}';
  document.head.appendChild(s);

  var isStandalone =
    (window.navigator && window.navigator.standalone === true) ||
    (window.matchMedia &&
      window.matchMedia('(display-mode: standalone), (display-mode: fullscreen)').matches);
  if (isStandalone) {
    document.documentElement.classList.add('ios-standalone');
  }

  document.documentElement.classList.add('preload');
})();
