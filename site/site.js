(function () {
  // ── Theme toggle ──
  var root = document.documentElement;
  var saved = null;
  try { saved = localStorage.getItem('slcli-theme'); } catch (_) {}
  if (saved === 'light' || saved === 'dark') {
    root.dataset.theme = saved;
  }

  function syncThemeButtons() {
    var isLight = root.dataset.theme === 'light';
    document.querySelectorAll('[data-theme-toggle]').forEach(function (btn) {
      btn.setAttribute('aria-pressed', String(isLight));
      btn.setAttribute('aria-label', isLight ? 'Switch to dark theme' : 'Switch to light theme');
    });
  }
  syncThemeButtons();

  document.querySelectorAll('[data-theme-toggle]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var next = root.dataset.theme === 'light' ? 'dark' : 'light';
      root.dataset.theme = next;
      try { localStorage.setItem('slcli-theme', next); } catch (_) {}
      syncThemeButtons();
    });
  });

  // ── Copy to clipboard ──
  var copyFeedback = new WeakMap();
  var copyStatus = document.createElement('div');
  copyStatus.className = 'visually-hidden';
  copyStatus.setAttribute('role', 'status');
  copyStatus.setAttribute('aria-live', 'polite');
  copyStatus.setAttribute('aria-atomic', 'true');
  document.body.appendChild(copyStatus);

  async function copyText(text, btn) {
    copyStatus.textContent = '';
    var state = copyFeedback.get(btn);
    if (!state) {
      state = { label: btn.textContent, request: 0 };
      copyFeedback.set(btn, state);
    }
    clearTimeout(state.timer);
    var request = ++state.request;
    try {
      if (!navigator.clipboard) throw new Error('Clipboard API is unavailable');
      await navigator.clipboard.writeText(text);
      if (copyFeedback.get(btn) !== state || state.request !== request) return;
      btn.textContent = 'Copied';
      btn.classList.add('copied');
      copyStatus.textContent = 'Copied to clipboard.';
      state.timer = setTimeout(function () {
        btn.textContent = state.label;
        btn.classList.remove('copied');
        copyFeedback.delete(btn);
      }, 1600);
    } catch (error) {
      if (copyFeedback.get(btn) === state && state.request === request) {
        btn.textContent = state.label;
        btn.classList.remove('copied');
        copyFeedback.delete(btn);
      }
      console.error('Unable to copy to clipboard:', error);
      window.alert('Copy failed. Please select and copy the text manually.');
    }
  }

  document.querySelectorAll('[data-copy]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      copyText(btn.getAttribute('data-copy') || '', btn);
    });
  });

  document.querySelectorAll('.docs-content pre, .code-block pre').forEach(function (pre) {
    if (pre.parentElement && pre.parentElement.classList.contains('code-wrap')) return;
    var wrap = document.createElement('div');
    wrap.className = 'code-wrap';
    pre.parentNode.insertBefore(wrap, pre);
    wrap.appendChild(pre);

    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'copy-btn';
    btn.textContent = 'Copy';
    btn.setAttribute('aria-label', 'Copy code to clipboard');
    btn.addEventListener('click', function () {
      var code = pre.querySelector('code');
      copyText((code ? code.textContent : pre.textContent).trim(), btn);
    });
    wrap.appendChild(btn);
  });

  // ── Accessible install tabs ──
  var tabBtns = Array.prototype.slice.call(document.querySelectorAll('.install-tab-btn'));
  if (tabBtns.length) {
    function activateTab(btn) {
      var tab = btn.dataset.tab;
      tabBtns.forEach(function (b) {
        var active = b === btn;
        b.classList.toggle('active', active);
        b.setAttribute('aria-selected', String(active));
        b.tabIndex = active ? 0 : -1;
      });
      document.querySelectorAll('.install-tab-pane').forEach(function (p) {
        p.classList.toggle('active', p.dataset.pane === tab);
      });
    }

    tabBtns.forEach(function (btn, idx) {
      btn.addEventListener('click', function () { activateTab(btn); });
      btn.addEventListener('keydown', function (e) {
        if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
        e.preventDefault();
        var next = (idx + (e.key === 'ArrowRight' ? 1 : -1) + tabBtns.length) % tabBtns.length;
        activateTab(tabBtns[next]);
        tabBtns[next].focus();
      });
    });
  }

  // ── Live command filter (commands.html) ──
  var filterInput = document.querySelector('[data-cmd-filter]');
  if (filterInput) {
    var emptyMsg = document.querySelector('[data-cmd-empty]');
    function applyFilter() {
      var q = filterInput.value.trim().toLowerCase();
      var visibleCards = 0;

      document.querySelectorAll('.cmd-group').forEach(function (card) {
        var match = !q || card.textContent.toLowerCase().indexOf(q) !== -1;
        card.hidden = !match;
        if (match) visibleCards++;
      });

      document.querySelectorAll('.sidebar-group[data-cmd-group]').forEach(function (group) {
        var any = false;
        group.querySelectorAll('.sidebar-link').forEach(function (link) {
          var match = !q || link.textContent.toLowerCase().indexOf(q) !== -1;
          link.hidden = !match;
          if (match) any = true;
        });
        group.hidden = !any;
      });

      if (emptyMsg) emptyMsg.hidden = visibleCards > 0;
    }

    filterInput.addEventListener('input', applyFilter);
  }
})();
