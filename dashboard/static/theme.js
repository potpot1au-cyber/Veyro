/* Adds a "Back to Home" link (to the landing page at "/") to the dashboard sidebar and login card.
   Self-contained add-on: does not modify app.js. Remove the <script> tag in index.html to revert. */
(function () {
  var ICON = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 11l9-8 9 8"/><path d="M5 10v10h14V10"/></svg>';

  var css = document.createElement('style');
  css.textContent =
    '.home-link{display:flex;align-items:center;gap:11px;padding:10px 14px;margin:0 0 12px;border-radius:12px;' +
    'color:#e9d5ff;font-weight:600;border:1px solid rgba(167,139,250,.25);background:rgba(139,92,246,.12);' +
    'transition:background .2s,border-color .2s,transform .2s;cursor:pointer;text-decoration:none}' +
    '.home-link:hover{background:rgba(139,92,246,.24);border-color:rgba(192,132,252,.55);transform:translateY(-1px)}' +
    '.home-link svg{flex:none}' +
    '.login .home-link{justify-content:center;margin:16px 0 0}';
  document.head.appendChild(css);

  function make() {
    var a = document.createElement('a');
    a.className = 'home-link';
    a.href = '/';
    a.innerHTML = ICON + '<span>Back to Home</span>';
    a.addEventListener('click', function (e) {
      e.preventDefault();
      e.stopPropagation();
      window.location.href = '/';
    });
    return a;
  }

  function add() {
    var side = document.querySelector('.side');
    if (side && !side.querySelector('.home-link')) {
      // Top of the sidebar, right under the logo, so it is always visible.
      var brand = side.querySelector('.brand');
      if (brand && brand.parentNode === side) side.insertBefore(make(), brand.nextSibling);
      else side.insertBefore(make(), side.firstChild);
    }
    var card = document.querySelector('.login .card');
    if (card && !card.querySelector('.home-link')) card.appendChild(make());
  }

  new MutationObserver(add).observe(document.documentElement, { childList: true, subtree: true });
  add();
})();
