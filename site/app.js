(function () {
  'use strict';

  var PAGE_SIZE = 24;
  var filters = ['all', 'mirrored', 'pending'];
  var sorts = ['id', 'count', 'name'];
  var collator = new Intl.Collator('zh-CN', { numeric: true, sensitivity: 'base' });
  var numberFormat = new Intl.NumberFormat('zh-CN');
  var baseURL = new URL('./', window.location.href);
  var packs = [];
  var ordered = {};
  var loaded = false;
  var state = readURL();
  var searchTimer;
  var toastTimer;
  var currentPack;
  var previousFocus;
  var activeRequest;

  function byId(id) { return document.getElementById(id); }
  var search = byId('search');
  var sort = byId('sort');
  var grid = byId('pack-grid');
  var message = byId('catalog-message');
  var summary = byId('results-summary');
  var dialog = byId('pack-dialog');
  var filterButtons = Array.from(document.querySelectorAll('[data-filter]'));

  function element(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function icon(name) {
    var svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', 'icon');
    svg.setAttribute('aria-hidden', 'true');
    var use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    use.setAttribute('href', '#icon-' + name);
    svg.appendChild(use);
    return svg;
  }

  function normalize(text) {
    return String(text || '').normalize('NFKC').toLocaleLowerCase('zh-CN');
  }

  function positiveNumber(value) {
    var number = Number(value);
    return Number.isFinite(number) && number >= 0 ? number : 0;
  }

  function externalLink(value) {
    if (typeof value !== 'string' || !value) return null;
    try {
      var url = new URL(value);
      return url.protocol === 'https:' && !url.username && !url.password ? url.href : null;
    } catch (error) { return null; }
  }

  function previewLink(value) {
    if (typeof value !== 'string' || !value) return null;
    try {
      var url = new URL(value, baseURL);
      var directory = new URL('previews/', baseURL);
      return url.origin === directory.origin && url.pathname.indexOf(directory.pathname) === 0 &&
        /\.webp$/i.test(url.pathname) ? url.href : null;
    } catch (error) { return null; }
  }

  function readURL() {
    var params = new URL(window.location.href).searchParams;
    return {
      q: (params.get('q') || '').slice(0, 200),
      filter: filters.indexOf(params.get('filter')) >= 0 ? params.get('filter') : 'all',
      sort: sorts.indexOf(params.get('sort')) >= 0 ? params.get('sort') : 'id',
      page: Math.max(1, Math.floor(Number(params.get('page')) || 1))
    };
  }

  function writeURL() {
    var url = new URL(window.location.href);
    [['q', state.q.trim()], ['filter', state.filter === 'all' ? '' : state.filter],
      ['sort', state.sort === 'id' ? '' : state.sort], ['page', state.page === 1 ? '' : String(state.page)]]
      .forEach(function (entry) {
        if (entry[1]) url.searchParams.set(entry[0], entry[1]);
        else url.searchParams.delete(entry[0]);
      });
    try { window.history.replaceState(null, '', url.href); } catch (error) { /* Browsing remains usable. */ }
  }

  function cleanPack(raw) {
    var links = raw.links || {};
    var pack = {
      id: String(raw.id || ''),
      pack_key: String(raw.pack_key || ''),
      name: String(raw.name || '未命名表情包'),
      count: positiveNumber(raw.count),
      source_file: String(raw.source_file || ''),
      preview: previewLink(raw.preview),
      status: ['ready', 'stale', 'pending'].indexOf(raw.status) >= 0 ? raw.status : 'pending',
      links: {
        bilibili: externalLink(links.bilibili),
        cdn: externalLink(links.cdn),
        github: externalLink(links.github),
        source: externalLink(links.source)
      }
    };
    pack.mirrored = Boolean(raw.mirrored && pack.links.cdn && pack.links.github);
    pack.searchText = normalize(pack.name + ' ' + pack.id + ' ' + pack.source_file);
    return pack;
  }

  function showMessage(title, description, action) {
    message.replaceChildren(icon('grid'), element('h3', '', title), element('p', '', description));
    if (action) {
      var button = element('button', 'button button-secondary', action.label);
      button.type = 'button';
      button.addEventListener('click', action.run);
      message.appendChild(button);
    }
    message.hidden = false;
  }

  function tagFor(pack) {
    if (pack.status === 'stale') return element('span', 'pack-tag stale', '预览待更新');
    if (!pack.preview || pack.status === 'pending') return element('span', 'pack-tag pending', '预览待生成');
    if (pack.mirrored) return element('span', 'pack-tag mirrored', '有仓库镜像');
    return element('span', 'pack-tag', '原生清单');
  }

  function placeholder(text) {
    var node = element('div', 'preview-placeholder');
    node.append(icon('grid'), element('span', '', text));
    return node;
  }

  function makeCopyButton(pack, provider, label, className) {
    var button = element('button', className || 'copy-button');
    button.type = 'button';
    button.dataset.label = label;
    button.append(icon('copy'), element('span', '', label));
    var providerLabel = { bilibili: 'Bilibili 原生图片清单', cdn: '仓库加速清单', github: 'GitHub 原始清单' };
    button.setAttribute('aria-label', '复制“' + pack.name + '”的' + providerLabel[provider]);
    button.disabled = !pack.links[provider];
    button.addEventListener('click', function () { copyLink(pack, provider, button); });
    return button;
  }

  function card(pack) {
    var article = element('article', 'pack-card');
    var preview = element('button', 'pack-preview');
    preview.type = 'button';
    preview.setAttribute('aria-label', '查看“' + pack.name + '”的完整预览，' + pack.count + ' 个表情');
    preview.addEventListener('click', function () { openPack(pack, preview); });
    if (pack.preview) {
      var image = element('img');
      image.loading = 'lazy';
      image.decoding = 'async';
      image.width = 800;
      image.height = 510;
      image.alt = pack.name + '表情包预览';
      image.addEventListener('load', function () {
        image.classList.toggle('is-compact', image.naturalHeight <= image.naturalWidth * 0.8);
      }, { once: true });
      image.addEventListener('error', function () {
        preview.replaceChildren(placeholder('预览暂时不可用'));
      }, { once: true });
      image.src = pack.preview;
      preview.append(image, element('span', 'preview-label', '查看完整预览'));
    } else {
      preview.appendChild(placeholder('整包预览待生成'));
    }

    var content = element('div', 'card-content');
    var title = element('h3', 'card-title', pack.name);
    title.title = pack.name;
    var description = element('p', 'card-description');
    description.append(element('span', '', '#' + pack.id), element('span', 'separator', '·'),
      element('span', '', numberFormat.format(pack.count) + ' 个表情'));
    var bottom = element('div', 'card-bottom');
    bottom.append(tagFor(pack), makeCopyButton(pack, 'bilibili', '复制原生'));
    content.append(title, description, bottom);
    article.append(preview, content);
    return article;
  }

  function render(options) {
    if (!loaded) return;
    options = options || {};
    search.value = state.q;
    sort.value = state.sort;
    byId('search-clear').hidden = !state.q;
    byId('reset-filters').hidden = !state.q && state.filter === 'all' && state.sort === 'id';
    filterButtons.forEach(function (button) {
      var active = button.dataset.filter === state.filter;
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-pressed', String(active));
    });

    var query = normalize(state.q).trim();
    var exactId = /^#\d+$/.test(query) ? query.slice(1) : null;
    var terms = query.split(/\s+/).filter(Boolean);
    var matches = ordered[state.sort].filter(function (pack) {
      if (state.filter === 'mirrored' && !pack.mirrored) return false;
      if (state.filter === 'pending' && pack.preview && pack.status === 'ready') return false;
      if (exactId !== null) return pack.id === exactId;
      return terms.every(function (term) { return pack.searchText.indexOf(term) >= 0; });
    });
    var totalPages = Math.max(1, Math.ceil(matches.length / PAGE_SIZE));
    state.page = Math.min(totalPages, Math.max(1, state.page));
    var start = (state.page - 1) * PAGE_SIZE;
    var visible = matches.slice(start, start + PAGE_SIZE);
    var fragment = document.createDocumentFragment();
    visible.forEach(function (pack) { fragment.appendChild(card(pack)); });
    grid.replaceChildren(fragment);
    grid.setAttribute('aria-busy', 'false');
    if (matches.length) {
      message.hidden = true;
      summary.textContent = '共 ' + numberFormat.format(matches.length) + ' 组表情，当前显示 ' +
        numberFormat.format(start + 1) + '–' + numberFormat.format(start + visible.length) + ' 组';
    } else {
      summary.textContent = '没有匹配的表情包';
      if (packs.length) {
        showMessage('没有找到这组表情', '试试更短的名称、其他编号，或清除当前筛选。',
          { label: '查看全部表情包', run: resetFilters });
      } else {
        showMessage('表情目录暂时为空', '同步完成后，这里会显示可浏览的表情包。');
      }
    }
    byId('pagination').hidden = totalPages <= 1;
    byId('page-number').value = String(state.page);
    byId('page-number').max = String(totalPages);
    byId('page-total').textContent = numberFormat.format(totalPages);
    byId('previous-page').disabled = state.page <= 1;
    byId('next-page').disabled = state.page >= totalPages;
    writeURL();
    if (options.scroll) {
      byId('catalog').scrollIntoView({
        behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth',
        block: 'start'
      });
    }
  }

  function resetFilters() {
    clearTimeout(searchTimer);
    state = { q: '', filter: 'all', sort: 'id', page: 1 };
    render();
    search.focus();
  }

  function openPack(pack, opener) {
    if (!dialog.open) previousFocus = opener || document.activeElement;
    currentPack = pack;
    byId('dialog-title').textContent = pack.name;
    byId('detail-id').textContent = '#' + pack.id;
    byId('detail-count').textContent = numberFormat.format(pack.count);
    byId('detail-source-file').textContent = pack.source_file;
    byId('detail-status').replaceChildren(tagFor(pack));
    byId('copy-fallback').hidden = true;
    var canvas = byId('detail-canvas');
    canvas.replaceChildren();
    if (pack.preview) {
      var image = element('img');
      image.alt = pack.name + '的完整预览，共 ' + pack.count + ' 个表情';
      image.decoding = 'async';
      image.addEventListener('error', function () {
        if (currentPack === pack && image.isConnected) {
          canvas.replaceChildren(placeholder('预览暂时无法加载，可稍后重试'));
        }
      }, { once: true });
      image.src = pack.preview;
      canvas.appendChild(image);
    } else {
      canvas.appendChild(placeholder('这个包的整张预览尚未生成'));
    }

    var actions = byId('detail-actions');
    actions.replaceChildren(makeCopyButton(pack, 'bilibili', '复制原生图片清单', 'button button-primary'));
    if (pack.mirrored) {
      actions.append(
        makeCopyButton(pack, 'cdn', '复制仓库加速清单', 'button button-secondary'),
        makeCopyButton(pack, 'github', '复制 GitHub 原始清单', 'button button-secondary')
      );
    }
    byId('mirror-note').textContent = pack.mirrored ?
      '同一组表情选择一种来源即可。' : '这个包提供原生清单；仓库镜像只覆盖已选下载的包。';
    var original = byId('original-preview');
    original.hidden = !pack.preview;
    if (pack.preview) original.href = pack.preview;
    else original.removeAttribute('href');
    var source = byId('source-link');
    source.hidden = !pack.links.source;
    if (pack.links.source) source.href = pack.links.source;
    else source.removeAttribute('href');
    dialog.querySelector('.source-details').open = false;
    if (!dialog.open) dialog.showModal();
    document.body.classList.add('dialog-open');
    dialog.querySelector('.dialog-body').scrollTop = 0;
    byId('dialog-close').focus();
  }

  function closePack() {
    if (dialog.open) dialog.close();
  }

  function toast(text) {
    clearTimeout(toastTimer);
    var node = byId('toast');
    (dialog.open ? dialog : document.body).appendChild(node);
    node.textContent = text;
    node.hidden = false;
    toastTimer = setTimeout(function () { node.hidden = true; }, 2400);
  }

  function copyLink(pack, provider, button) {
    var url = pack.links[provider];
    if (!url) return;
    var result;
    try {
      result = navigator.clipboard && window.isSecureContext ? navigator.clipboard.writeText(url) :
        Promise.reject(new Error('Clipboard unavailable'));
    } catch (error) { result = Promise.reject(error); }
    Promise.resolve(result).then(function () {
      var label = button.querySelector('span');
      var original = button.dataset.label;
      label.textContent = '已复制';
      button.classList.add('is-copied');
      toast('已复制“' + pack.name + '”的清单链接');
      setTimeout(function () { label.textContent = original; button.classList.remove('is-copied'); }, 1800);
    }).catch(function () {
      if (!dialog.open || currentPack !== pack) openPack(pack, button);
      byId('copy-fallback').hidden = false;
      var input = byId('copy-url');
      input.value = url;
      input.focus();
      input.select();
    });
  }

  function loadCatalog() {
    if (activeRequest) activeRequest.abort();
    var controller = new AbortController();
    activeRequest = controller;
    var deadline = setTimeout(function () { controller.abort(); }, 20000);
    loaded = false;
    grid.setAttribute('aria-busy', 'true');
    summary.textContent = '正在读取表情目录…';
    showMessage('正在读取表情目录', '加载完成后，就可以搜索和查看整包预览。');
    fetch(new URL('catalog.json', baseURL).href, { credentials: 'omit', signal: controller.signal })
      .then(function (response) {
        if (!response.ok) throw new Error('HTTP ' + response.status);
        return response.json();
      })
      .then(function (data) {
        if (activeRequest !== controller) return;
        if (!data || data.schema_version !== 1 || !Array.isArray(data.packs)) {
          throw new Error('Unsupported catalog format');
        }
        packs = data.packs.filter(function (pack) { return pack && typeof pack === 'object'; }).map(cleanPack);
        ordered.id = packs.slice().sort(function (a, b) {
          return collator.compare(a.id, b.id) || collator.compare(a.pack_key, b.pack_key);
        });
        ordered.count = ordered.id.slice().sort(function (a, b) { return b.count - a.count; });
        ordered.name = ordered.id.slice().sort(function (a, b) { return collator.compare(a.name, b.name); });
        var available = packs.filter(function (pack) { return Boolean(pack.preview); }).length;
        var mirrored = packs.filter(function (pack) { return pack.mirrored; }).length;
        var pending = packs.filter(function (pack) { return !pack.preview || pack.status !== 'ready'; }).length;
        var count = packs.reduce(function (total, pack) { return total + pack.count; }, 0);
        byId('stat-packs').textContent = numberFormat.format(packs.length);
        byId('stat-emoticons').textContent = numberFormat.format(count);
        byId('stat-previews').textContent = numberFormat.format(available);
        byId('filter-all-count').textContent = numberFormat.format(packs.length);
        byId('filter-mirrored-count').textContent = numberFormat.format(mirrored);
        byId('filter-pending-count').textContent = numberFormat.format(pending);
        if (/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(data.repository || '')) {
          byId('repository-link').href = 'https://github.com/' + data.repository;
        }
        search.disabled = false;
        sort.disabled = false;
        filterButtons.forEach(function (button) { button.disabled = false; });
        loaded = true;
        render();
      })
      .catch(function (error) {
        if (activeRequest !== controller) return;
        console.error('[emoticons] Catalog could not be loaded:', error);
        grid.setAttribute('aria-busy', 'false');
        summary.textContent = '表情目录暂时不可用';
        showMessage('暂时无法读取表情目录', '请检查网络后重试。如果站点刚刚发布，也可以稍后再打开。',
          { label: '重新加载', run: loadCatalog });
      }).finally(function () { clearTimeout(deadline); });
  }

  byId('search-form').addEventListener('submit', function (event) {
    event.preventDefault();
    clearTimeout(searchTimer);
    state.q = search.value;
    state.page = 1;
    render();
  });
  search.addEventListener('input', function () {
    clearTimeout(searchTimer);
    byId('search-clear').hidden = !search.value;
    searchTimer = setTimeout(function () {
      state.q = search.value;
      state.page = 1;
      render();
    }, 160);
  });
  byId('search-clear').addEventListener('click', function () {
    clearTimeout(searchTimer);
    state.q = '';
    state.page = 1;
    render();
    search.focus();
  });
  sort.addEventListener('change', function () { state.sort = sort.value; state.page = 1; render(); });
  filterButtons.forEach(function (button) {
    button.addEventListener('click', function () { state.filter = button.dataset.filter; state.page = 1; render(); });
  });
  byId('reset-filters').addEventListener('click', resetFilters);
  byId('previous-page').addEventListener('click', function () { state.page -= 1; render({ scroll: true }); });
  byId('next-page').addEventListener('click', function () { state.page += 1; render({ scroll: true }); });
  byId('page-number').addEventListener('change', function (event) {
    state.page = Math.max(1, Math.floor(Number(event.target.value) || 1));
    render({ scroll: true });
  });
  byId('page-number').addEventListener('keydown', function (event) {
    if (event.key === 'Enter') { event.preventDefault(); event.target.blur(); }
  });
  byId('dialog-close').addEventListener('click', closePack);
  dialog.addEventListener('click', function (event) {
    if (event.target !== dialog) return;
    var bounds = dialog.getBoundingClientRect();
    if (event.clientX < bounds.left || event.clientX > bounds.right ||
        event.clientY < bounds.top || event.clientY > bounds.bottom) closePack();
  });
  dialog.addEventListener('close', function () {
    document.body.classList.remove('dialog-open');
    byId('toast').hidden = true;
    document.body.appendChild(byId('toast'));
    if (previousFocus && previousFocus.isConnected) previousFocus.focus();
  });
  window.addEventListener('popstate', function () { clearTimeout(searchTimer); state = readURL(); render(); });
  document.addEventListener('keydown', function (event) {
    var tag = document.activeElement && document.activeElement.tagName;
    if (event.key === '/' && loaded && !dialog.open && !['INPUT', 'TEXTAREA', 'SELECT'].includes(tag) &&
        !document.activeElement.isContentEditable && !event.ctrlKey && !event.metaKey && !event.altKey) {
      event.preventDefault();
      search.focus();
    }
  });

  search.value = state.q;
  loadCatalog();
}());
