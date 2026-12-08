// Ascender starter docs: copy buttons, tabs, and the setup checklist.
// No outside scripts. Works when opened straight from disk.
(function () {
  // Copy buttons on every terminal block.
  document.querySelectorAll('.term').forEach(function (t) {
    var bar = t.querySelector('.bar');
    var pre = t.querySelector('pre');
    if (!bar || !pre) return;
    var b = document.createElement('button');
    b.type = 'button';
    b.textContent = 'Copy';
    b.addEventListener('click', function () {
      var text = Array.from(pre.childNodes).map(function (n) {
        if (n.nodeType === 1 && n.classList.contains('p')) return '';
        return n.textContent;
      }).join('');
      text = text.split('\n').filter(function (l) { return !/^\s*#/.test(l); }).join('\n').trim();
      var done = function () { b.textContent = 'Copied'; setTimeout(function () { b.textContent = 'Copy'; }, 1400); };
      if (navigator.clipboard) navigator.clipboard.writeText(text).then(done, done); else done();
    });
    bar.appendChild(b);
  });

  // Tabs.
  document.querySelectorAll('.tabs').forEach(function (tabs) {
    var btns = tabs.querySelectorAll('.tl button');
    var panes = tabs.querySelectorAll('.tp');
    btns.forEach(function (btn, i) {
      btn.addEventListener('click', function () {
        btns.forEach(function (x) { x.classList.remove('on'); });
        panes.forEach(function (x) { x.classList.remove('on'); });
        btn.classList.add('on');
        panes[i].classList.add('on');
      });
    });
  });

  // Setup checklist, kept in this browser only.
  var list = document.querySelector('.check[data-key]');
  if (list) {
    var key = 'ascender-docs-' + list.dataset.key;
    var saved = {};
    try { saved = JSON.parse(localStorage.getItem(key) || '{}'); } catch (e) { saved = {}; }
    var items = list.querySelectorAll('li');
    var bar = document.querySelector('.progress span');
    var count = document.querySelector('[data-count]');
    var update = function () {
      var n = list.querySelectorAll('li.done').length;
      if (bar) bar.style.width = (100 * n / items.length) + '%';
      if (count) count.textContent = n + ' of ' + items.length + ' done';
    };
    items.forEach(function (li, i) {
      if (saved[i]) li.classList.add('done');
      li.addEventListener('click', function () {
        li.classList.toggle('done');
        saved[i] = li.classList.contains('done');
        try { localStorage.setItem(key, JSON.stringify(saved)); } catch (e) {}
        update();
      });
    });
    update();
  }
})();
