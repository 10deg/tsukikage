/* Dock the simulator's existing controls, canvases and dialogs in the workbench. */
'use strict';

(() => {
  const byId = id => document.getElementById(id);
  const layout = byId('layout');
  const viewsGrid = layout.querySelector('.views');
  const left = byId('col-left');
  const events = layout.querySelector('.pane-b');
  const full = element('div', 'workspace-full');
  const floatAnchors = element('div', 'workspace-float-anchors');
  const layer = element('div', 'workspace-floats');
  const overlayLayer = element('div', 'workspace-overlays');
  const controlsLayer = element('div', 'workspace-control-layer disk-head');
  const annotationLayer = element('div', 'workspace-annotation-layer');
  overlayLayer.append(controlsLayer, annotationLayer);
  const popupHeads = new WeakMap();
  const popupWindows = [];
  const panels = new Map();
  const docks = {left, full, events};
  const dockNames = {left: '观测栏', full: '主视图', events: '事件栏'};
  const storageKey = 'moon-workspace-layout-v3';
  const phoneLayout = matchMedia('(max-width: 670px), (max-width: 1000px) and (pointer: coarse)');
  const hasTouch = navigator.maxTouchPoints > 0;
  const iconPaths = {
    layout: 'M3 5h18v14H3zM8 5v14m8-14v14',
    minus: 'M6 12h12',
    expand: 'M6 12h12m-6-6v12',
    float: 'M4 4h16v16H4zM4 9h16m-8 5h4v3h-4z',
    dock: 'M4 4h16v16H4zM10 4v16m3-8h4',
    layerTop: 'M4 5h16M7 13l5-5 5 5m-5-5v11M5 19h14',
    reset: 'M5 10a7 7 0 1 1 .6 6M5 5v5h5',
    more: 'M6 12h.01m6 0h.01m6 0h.01',
    close: 'm6 6 12 12M18 6 6 18',
    horizontal: 'M12 4v16m-3-13-5 5 5 5Zm6 0 5 5-5 5Z',
    vertical: 'M4 12h16m-13-3 5-5 5 5Zm0 6 5 5 5-5Z',
    measure: 'm4 15 11-11 5 5L9 20Zm4-4 2 2m2-6 2 2',
    focus: 'M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5m5-3h6m-3-3v6',
    editBox: 'M3 9V4h5m6 0h6v5M3 15v5h6m3-5 5-5 3 3-5 5-4 1 1-4Z',
    fit: 'M9 4H4v5m11-5h5v5m0 6v5h-5m-6 0H4v-5',
    clockwise: 'M4 11a8 8 0 0 1 13.7-5.7L20 8m0-5v5h-5m5 5a8 8 0 0 1-13.7 5.7L4 16m0 5v-5h5',
    sync: 'M4 8h14m-4-4 4 4-4 4m6 4H6m4-4-4 4 4 4',
    download: 'M12 4v11m-4-4 4 4 4-4M5 16v4h14v-4',
    sliders: 'M4 6h16M4 12h16M4 18h16M8 4v4m8 2v4m-6 2v4',
    moon: 'M20 15A8.5 8.5 0 0 1 9 4a8.5 8.5 0 1 0 11 11Z',
    terrain: 'M3 19 9 8l3 5 3-9 6 15H3Zm4-7 2 2 2-2',
    earthshine: 'M17 14a6 6 0 1 1-7-8 6 6 0 0 0 7 8Zm1-11v6m-3-3h6',
    chart: 'M5 5v14h14M8 14l3-4 3 2 4-5',
    sky: 'M4 18h16M7 15a5 5 0 0 1 10 0m-5-9V4M6 9 4 7m14 2 2-2',
    sun: 'M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM12 3v2m0 14v2M3 12h2m14 0h2M6 6l1.5 1.5m9 9L18 18M6 18l1.5-1.5m9-9L18 6',
    lighting: 'M9 3h6M10 3v6l-5 9a2 2 0 0 0 2 3h10a2 2 0 0 0 2-3l-5-9V3M8 15h8',
    calculator: 'M6 3h12v18H6zM9 7h6M9 11h1m4 0h1m-6 4h1m4 0h1m-6 3h1m4 0h1',
    diameter: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM6 12h12m-9-3-3 3 3 3m6-6 3 3-3 3',
    grip: 'M9 5h.01m6 0h.01M9 9.7h.01m6 0h.01M9 14.3h.01m6 0h.01M9 19h.01m6 0h.01',
    calendar: 'M4 6h16v14H4zm4-2v4m8-4v4M4 10h16m-8 3v4m-2-2h4',
    stereo: 'M3 9h18v6a2 2 0 0 1-2 2h-3l-2-3h-4l-2 3H5a2 2 0 0 1-2-2zm3 4h2m8 0h2',
    layers: 'm4 9 8-5 8 5-8 5Zm0 4 8 5 8-5M4 17l8 5 8-5',
    folder: 'M4 7h6l2 2h8v10H4z',
    clock: 'M20 12a8 8 0 1 1-16 0 8 8 0 0 1 16 0Zm-8-4v4l3 2',
    up: 'm6 15 6-6 6 6',
    down: 'm6 9 6 6 6-6',
    previous: 'm15 6-6 6 6 6',
    next: 'm9 6 6 6-6 6',
    search: 'M15.5 10a5.5 5.5 0 1 1-11 0 5.5 5.5 0 0 1 11 0Zm-1.6 3.9 5.6 5.6',
    hand: 'M8 12V7a1.5 1.5 0 0 1 3 0v4-6a1.5 1.5 0 0 1 3 0v6-3a1.5 1.5 0 0 1 3 0v6-2a1.5 1.5 0 0 1 3 0v4a6 6 0 0 1-6 6h-2c-2 0-4-1-5-3l-3-4a1.5 1.5 0 0 1 2-2l2 2',
  };
  let activeMenu = null;
  let activePopup = null;
  let gesture = null;
  let topLayer = 0;
  const popupResize = new ResizeObserver(() => { if (activePopup) positionPopup(activePopup); });

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }

  function icon(button, name, label) {
    button.classList.add('workspace-icon');
    button.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" '
      + 'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="'
      + iconPaths[name] + '"/></svg>';
    if (label) {
      button.title = label;
      button.setAttribute('aria-label', label);
    }
    return button;
  }

  function iconButton(name, label) {
    const button = element('button', 'ghost workspace-action');
    button.type = 'button';
    return icon(button, name, label);
  }

  function toolIcon(id, name, label) {
    const button = byId(id);
    const title = button.title;
    icon(button, name, label);
    if (title) button.title = title;
    return button;
  }

  function addActionIcon(button, name) {
    button.classList.add('workspace-text-action');
    button.prepend(icon(element('span', 'workspace-text-icon'), name));
    return button;
  }

  function positionPopup(popup) {
    if (popup.window?.placed) {
      position(popup.window, popup.window.x, popup.window.y);
      return;
    }
    const anchor = popup.anchor.getBoundingClientRect();
    const bounds = popup.content.getBoundingClientRect();
    const edge = 6;
    const viewportWidth = document.documentElement.clientWidth;
    let preferredX = popup.alignStart ? anchor.left : anchor.right - bounds.width;
    let preferredY = popup.below ? anchor.bottom + edge : anchor.top - bounds.height - edge;
    if (popup.below && preferredY + bounds.height > window.innerHeight - edge) {
      const above = anchor.top - bounds.height - edge;
      if (above >= edge) preferredY = above;
    }
    if (popup.beside) {
      preferredX = popup.beside === 'right' ? anchor.right + edge : anchor.left - bounds.width - edge;
      preferredY = anchor.top;
      if (popup.beside === 'right' && preferredX + bounds.width > viewportWidth - edge) {
        const left = anchor.left - bounds.width - edge;
        preferredX = left >= edge ? left : anchor.right - bounds.width;
        if (left < edge) preferredY = anchor.bottom + edge;
      }
    }
    const x = Math.max(edge, Math.min(preferredX, viewportWidth - bounds.width - edge));
    const y = Math.max(edge, Math.min(preferredY, window.innerHeight - bounds.height - edge));
    popup.content.style.left = x + 'px';
    popup.content.style.top = y + 'px';
  }

  function closePopup(focus = false) {
    if (!activePopup) return;
    const current = activePopup;
    activePopup = null;
    current.content.hidden = true;
    current.button.setAttribute('aria-expanded', 'false');
    if (focus) {
      const trigger = current.button.getClientRects().length ? current.button : current.fallbackFocus;
      trigger?.focus({preventScroll: true});
    }
  }

  function registerPopup(button, content, {anchor = button, beside, below = false, alignStart = false, onOpen, movable = false} = {}) {
    content.classList.add('workspace-control-popup');
    content.hidden = true;
    button.setAttribute('aria-controls', content.id);
    button.setAttribute('aria-expanded', 'false');
    controlsLayer.append(content);
    popupResize.observe(content);

    const popup = {button, content, anchor, beside, below, alignStart};
    if (movable) {
      popup.window = {panel: content, popup: true};
      popupWindows.push(popup.window);
      if (!popupHeads.has(content)) {
        const head = content.querySelector(':scope > .pane-head') || element('div', 'pane-head');
        const title = head.querySelector('h3') || element('h3', 'workspace-popup-title');
        head.prepend(title);
        head.classList.add('workspace-popup-drag');
        content.prepend(head);
        const body = element('div', 'workspace-popup-body');
        body.append(...[...content.children].filter(node => node !== head));
        content.append(body);
        content.classList.add('workspace-resizable-popup');
        head.addEventListener('pointerdown', event => {
          if (!event.target.closest('button, input, label, select, a, summary')) startDrag(event, activePopup.window);
        });
        installResizeHandles(popup.window);
        popupHeads.set(content, title);
      }
    }
    button.addEventListener('keydown', event => {
      if ((event.key === 'ArrowDown' || (event.key === 'Tab' && !event.shiftKey)) && activePopup === popup) {
        const first = [...content.querySelectorAll('button:enabled, select:enabled, input:enabled, a[href]')]
          .find(node => node.getClientRects().length);
        if (first) {
          event.preventDefault();
          first.focus();
        }
      }
    });
    button.addEventListener('click', () => {
      const reopen = activePopup !== popup;
      const fallbackFocus = activePopup?.content.contains(button) ? activePopup.button : null;
      closePopup();
      if (!reopen) return;
      popup.fallbackFocus = fallbackFocus;
      onOpen?.();
      content.hidden = false;
      content.style.zIndex = String(++topLayer);
      button.setAttribute('aria-expanded', 'true');
      activePopup = popup;
      if (popup.window) {
        popupHeads.get(content).textContent = button.textContent.trim() || button.getAttribute('aria-label');
        paintFloatSize(popup.window);
      }
      positionPopup(popup);
    });
    return button;
  }

  function cornerPopup(name, label, content, anchor, options = {}) {
    const button = iconButton(name, label);
    button.classList.remove('workspace-action');
    const title = element('h3', 'workspace-popup-title', label);
    content.classList.add('workspace-corner-popup');
    content.prepend(title);
    return registerPopup(button, content, {anchor, ...options});
  }

  function installTitleOverflow(header, owner, minimumWidth, items, extra = []) {
    const menu = element('div', 'workspace-title-overflow');
    menu.id = owner + '-title-overflow';
    menu.append(...extra);
    const more = iconButton('more', owner === 'disk' ? '更多全月面操作' : '更多模拟图像操作');
    more.classList.add('workspace-title-more');
    more.hidden = !extra.length;
    header.append(registerPopup(more, menu, {below: true}));
    menu.addEventListener('click', event => {
      if (event.target.closest('button') && activePopup?.content === menu) closePopup(!activeMenu);
    });
    const slots = items.map(control => {
      const marker = document.createComment('title control');
      control.before(marker);
      return {control, marker};
    });
    function update(width) {
      const narrow = width < minimumWidth;
      if (header.classList.contains('workspace-title-compact') === narrow) return;
      if (!narrow && activePopup?.content === menu) closePopup();
      const movedFocus = slots.some(({control}) => control.contains(document.activeElement));
      for (const {control, marker} of slots) {
        if (narrow) menu.append(control);
        else marker.after(control);
      }
      header.classList.toggle('workspace-title-compact', narrow);
      more.hidden = !narrow && !extra.length;
      if (narrow && movedFocus) more.focus({preventScroll: true});
      if (activePopup) {
        if (narrow && menu.contains(activePopup.button)) activePopup.fallbackFocus = more;
        positionPopup(activePopup);
      }
    }
    new ResizeObserver(([entry]) => update(entry.contentRect.width)).observe(header);
  }

  const toolbar = layout.querySelector('.col-actions');
  const brand = element('header', 'workspace-brand-bar');
  const title = element('h1', 'workspace-brand', 'Tsukikage');
  const brandMark = element('img', 'workspace-brand-mark');
  brandMark.src = '/static/tsukikage-logo.png';
  brandMark.alt = '';
  title.prepend(brandMark);
  brand.append(title, byId('app-version'));
  const tools = element('div', 'workspace-quick-tools');
  tools.id = 'workspace-features';
  tools.addEventListener('click', event => {
    if (event.target.closest('button')) closePopup();
  });
  function addQuickTool(button, name, label) {
    button.setAttribute('aria-label', label);
    button.replaceChildren(element('span', 'workspace-tool-name', label));
    tools.append(addActionIcon(button, name));
    const windowId = {chart: 'curve-window', sky: 'sky-window', calculator: 'calculator-window'}[name]
      || 'experiment-window';
    const backdrop = byId(windowId).closest('.sky-backdrop');
    const reflect = () => button.setAttribute('aria-expanded', String(!backdrop.hidden
      && (windowId !== 'experiment-window' || experimentPaneForTool(name) === state.experimentTab)));
    button.setAttribute('aria-controls', windowId);
    reflect();
    new MutationObserver(reflect).observe(backdrop, {attributes: true, subtree: true, attributeFilter: ['hidden']});
  }
  function experimentPaneForTool(name) {
    return {sun: 'sun', calendar: 'birthday', stereo: 'naked'}[name];
  }
  addQuickTool(byId('curve-open'), 'chart', '曲线图');
  addQuickTool(byId('sky-open'), 'sky', '天空位置');
  for (const [tab, name] of [['sun', 'sun'], ['birthday', 'calendar']]) {
    const label = byId('experiment-tab-' + tab).textContent;
    const button = element('button', 'ghost mini');
    button.type = 'button';
    button.title = label;
    button.addEventListener('click', () => openExperiment(tab, button));
    addQuickTool(button, name, label);
  }
  const nakedEye = byId('experiment-open');
  nakedEye.title = '裸眼3D';
  addQuickTool(nakedEye, 'stereo', '裸眼3D');
  addQuickTool(byId('calculator-open'), 'calculator', '计算器');
  document.querySelector('#experiment-window .experiment-tabs').hidden = true;
  for (const [id, glyph, label] of [
    ['sky-close', 'close', '关闭天空位置'],
    ['curve-close', 'close', '关闭曲线图'],
    ['experiment-close', 'close', '关闭特色功能'],
    ['calculator-close', 'close', '关闭计算器'],
  ]) toolIcon(id, glyph, label).classList.add('workspace-action');
  layout.querySelector('.experiment-entry-row').hidden = true;
  byId('auto-refresh').closest('label').classList.add('workspace-auto-refresh');
  const status = byId('status');
  status.setAttribute('role', 'status');
  const statusPanel = element('footer', 'workspace-status');
  statusPanel.append(status);
  const reset = iconButton('layout', '恢复默认工作区布局');
  toolbar.append(reset);
  layout.prepend(brand, toolbar);
  layout.append(statusPanel);
  layout.after(layer, overlayLayer);

  const disk = layout.querySelector('.view-disk');
  const live = layout.querySelector('.view-info');
  const result = layout.querySelector('.view-stack');
  for (const divider of viewsGrid.querySelectorAll('.splitter')) divider.remove();
  const diskTitle = disk.querySelector('.disk-title-row');
  const cameraTools = element('div', 'workspace-camera-tools');
  const occultation = byId('occultation-track');
  occultation.textContent = '掩星轨迹';
  cameraTools.append(byId('viewpoint'), byId('disk-mirror-h'), byId('disk-mirror-v'),
    byId('view-3d'), occultation);
  const annotationButton = byId('label-more');
  annotationButton.className = 'ghost mini';
  annotationButton.textContent = '标注设置';
  annotationButton.setAttribute('aria-controls', 'label-bar');
  const labelBar = byId('label-bar');
  labelBar.classList.add('workspace-annotation-sidebar');
  labelBar.hidden = true;
  const labelHeading = element('div', 'workspace-annotation-heading');
  labelHeading.append(element('h3', '', '地貌标注设置'));
  const annotate = byId('annotate');
  annotate.textContent = '地貌标注';
  addActionIcon(annotate, 'layers');
  const featureSearch = byId('feature-search');
  featureSearch.placeholder = '搜索地貌';
  featureSearch.title = '中英文均可，选择地貌后将选框定位到该处';
  featureSearch.setAttribute('aria-label', '搜索地貌');
  const search = featureSearch.closest('label');
  search.classList.add('workspace-search');
  search.replaceChildren(icon(element('span', 'workspace-search-mark'), 'search'),
    featureSearch, byId('feature-options'));
  const density = byId('label-density').closest('label');
  density.classList.add('workspace-density');
  const measureButton = byId('measure-tool');
  diskTitle.append(cameraTools);
  function checkIcon(id, name, label) {
    const input = byId(id);
    const holder = input.closest('label');
    holder.className = 'workspace-state-toggle';
    input.setAttribute('aria-label', label);
    holder.title = label;
    holder.replaceChildren(input, icon(element('span'), name));
    return holder;
  }
  const shadow = checkIcon('label-shadow', 'moon', '夜面标注');
  const labelReset = byId('label-reset');
  labelReset.classList.remove('icon');
  labelReset.textContent = '复位';
  const annotationControls = element('div', 'workspace-annotation-switch');
  const annotationTools = element('div', 'workspace-annotation-switch workspace-annotation-tools');
  const annotationFold = iconButton('previous', '收起标注工具栏');
  annotationFold.id = 'annotation-toolbar-toggle';
  annotationTools.id = 'annotation-toolbar-adjustments';
  annotationControls.id = 'annotation-toolbar-controls';
  annotationFold.setAttribute('aria-controls', 'annotation-toolbar-controls annotation-toolbar-adjustments');
  const halo = iconButton('sun', '月面光晕');
  halo.id = 'disk-halo';
  halo.setAttribute('aria-pressed', 'true');
  halo.addEventListener('click', () => toggleDiskDisplay(halo.id));
  const diameter = iconButton('diameter', '视直径修正');
  diameter.id = 'disk-angular-scale';
  diameter.title = '按视直径显示相对大小，以 34 角分为 100% 基准';
  diameter.setAttribute('aria-pressed', 'true');
  diameter.addEventListener('click', () => toggleDiskDisplay(diameter.id));
  const earthshine = checkIcon('disk-earthshine', 'earthshine', '显示地照并随全月面保存');
  annotationControls.append(annotate, labelReset, density, shadow, diameter, halo, earthshine, measureButton);
  annotationTools.append(annotationButton, search, annotationFold);
  labelBar.querySelector('.label-divider').remove();
  const labelBody = element('div', 'workspace-annotation-body');
  labelBody.append(...labelBar.children);
  labelBar.append(labelHeading, labelBody);
  annotationLayer.append(labelBar);
  disk.prepend(diskTitle);
  disk.querySelector('.disk-head').remove();

  const scene = element('div', 'workspace-scene');
  const diskBody = byId('body-disk');
  const diskHud = element('div', 'workspace-disk-hud');
  const selectionInputs = diskBody.querySelector('.disk-selection');
  const simple = element('button', 'ghost mini workspace-simple', '简洁模式');
  simple.setAttribute('aria-pressed', 'false');
  const hudActions = element('div', 'workspace-hud-actions');
  const features = element('button', 'ghost mini workspace-features-toggle');
  features.id = 'workspace-features-toggle';
  features.type = 'button';
  features.title = '特色功能';
  features.setAttribute('aria-label', '特色功能');
  features.append(element('span', 'workspace-feature-caption', '特色功能'),
    icon(element('span', 'workspace-feature-chevron'), 'down'));
  registerPopup(features, tools, {alignStart: true});
  hudActions.append(features, simple);
  diskHud.append(hudActions, byId('coord-hud-disk'));
  diskBody.querySelector('.disk-bottom-hud').remove();
  diskBody.before(scene);
  scene.append(diskBody, floatAnchors, diskHud);
  viewsGrid.prepend(full);
  full.append(disk);
  const floatSlots = new Map([['live', element('div')], ['result', element('div')]]);
  floatAnchors.append(...floatSlots.values());

  const pointerTools = element('div', 'workspace-pointer-tools');
  pointerTools.setAttribute('role', 'group');
  pointerTools.setAttribute('aria-label', '月面选择、平移和缩放');
  const boxTool = toolIcon('selection-visible', 'focus', '隐藏选框');
  const panTool = iconButton('hand', '拖动月面');
  panTool.title = '拖动月面画布，保留选框在月面上的位置';
  const touchEdit = iconButton('editBox', '触屏编辑选框');
  touchEdit.classList.add('workspace-touch-edit');
  touchEdit.hidden = !hasTouch;
  const touchNew = element('button', 'ghost workspace-touch-new', '新建选框');
  touchNew.type = 'button';
  touchNew.setAttribute('aria-pressed', 'false');
  pointerTools.append(boxTool, touchEdit, panTool, disk.querySelector('[data-zoom="disk"]'));
  const canvasTools = element('div', 'workspace-canvas-tools');
  canvasTools.append(annotationControls, annotationTools);
  diskTitle.prepend(pointerTools);
  scene.append(canvasTools);
  diskBody.dataset.pointerMode = 'select';
  const setPanMode = enabled => {
    diskBody.dataset.pointerMode = enabled ? 'pan' : 'select';
    diskBody.style.cursor = enabled ? 'grab' : '';
    panTool.setAttribute('aria-pressed', String(enabled));
  };
  function setTouchSelection(mode = '') {
    if (mode) {
      if (measure.on) setMeasureOn(false);
      setPanMode(false);
      if (state.selectionHidden) setSelectionVisible(true);
      diskBody.dataset.touchSelection = mode;
    } else delete diskBody.dataset.touchSelection;
    touchEdit.setAttribute('aria-pressed', String(Boolean(mode)));
    touchNew.setAttribute('aria-pressed', String(mode === 'new'));
    drawSelection();
  }
  touchEdit.addEventListener('click', () => {
    const mode = diskBody.dataset.touchSelection ? '' : 'edit';
    setTouchSelection(mode);
    if (mode) setStatus(state.selection ? '触屏编辑：拖动选框内部、边或角' : '触屏编辑：在月面拖动创建选框');
  });
  touchNew.addEventListener('click', () => {
    setTouchSelection('new');
    closePopup(true);
    setStatus('在月面拖动新建选框');
  });
  diskBody.addEventListener('touch-selection-created', () => setTouchSelection('edit'));
  panTool.addEventListener('click', () => {
    if (measure.on) setMeasureOn(false);
    setTouchSelection();
    setPanMode(!diskPanMode());
    drawSelection();
  });
  boxTool.addEventListener('click', () => {
    if (measure.on) setMeasureOn(false);
    if (diskBody.dataset.touchSelection) setTouchSelection();
  });
  new MutationObserver(() => {
    if (!measure.on) return;
    setTouchSelection();
    setPanMode(false);
  }).observe(measureButton, {attributes: true, attributeFilter: ['aria-pressed']});
  setPanMode(false);
  touchEdit.setAttribute('aria-pressed', 'false');

  const diskStage = byId('disk-stack');
  const diskSurface = element('div', 'workspace-disk-surface');
  diskStage.append(diskSurface);
  const haloLayer = element('canvas');
  haloLayer.id = 'disk-halo-layer';
  haloLayer.hidden = true;
  haloLayer.setAttribute('aria-hidden', 'true');
  const photo = element('img');
  photo.id = 'disk-photo';
  photo.alt = '';
  photo.hidden = true;
  diskSurface.append(byId('disk'), photo, haloLayer);
  views.disk.transformTarget = diskSurface;

  const diskToolbar = byId('preview-tools').closest('.view-toolbar');
  diskToolbar.className = 'workspace-preview-actions';
  pointerTools.append(diskToolbar);
  const previewSettings = byId('preview-tools');
  const resolution = byId('preview-px').closest('.preview-resolution');
  const previewSettingsButton = cornerPopup('sliders', '预览设置', previewSettings, diskToolbar, {beside: 'right'});
  const diskSaveButton = cornerPopup('download', '保存全月面', byId('disk-save-bar'), diskToolbar, {beside: 'right'});
  diskToolbar.append(resolution, previewSettingsButton, diskSaveButton);

  const liveTitle = live.querySelector('figcaption');
  const liveCaption = byId('info-tabs');
  liveCaption.className = 'view-title';
  liveCaption.textContent = '实时特写';
  liveTitle.append(byId('live-zoom'));
  const liveInfo = byId('magnify-info');
  liveInfo.className = 'view-foot';
  const liveBody = byId('body-info');
  liveBody.after(liveInfo);
  selectionInputs.id = 'selection-coordinates';
  function cornerToggle(label, ...controls) {
    const button = iconButton('previous', '展开' + label);
    button.classList.remove('workspace-action');
    button.classList.add('workspace-corner-toggle');
    button.setAttribute('aria-controls', controls.map(control => control.id).join(' '));
    const setExpanded = expanded => {
      for (const control of controls) control.hidden = !expanded;
      button.setAttribute('aria-expanded', String(expanded));
      icon(button, expanded ? 'next' : 'previous', (expanded ? '折叠' : '展开') + label);
    };
    button.addEventListener('click', () => setExpanded(controls[0].hidden));
    setExpanded(false);
    return {button, setExpanded};
  }
  const coordinateTools = cornerToggle('中心坐标', selectionInputs);
  const coordinatesBar = element('div', 'workspace-live-coordinates');
  coordinatesBar.append(coordinateTools.button, selectionInputs);
  liveBody.append(coordinatesBar);
  coordinatesBar.append(toolIcon('sel-reset-rot', 'reset', '旋转角归零'));

  const resultTitle = result.querySelector('figcaption');
  const tabs = byId('result-tabs');
  tabs.setAttribute('role', 'group');
  tabs.setAttribute('aria-label', '模拟图像');
  for (const tab of document.querySelectorAll('#result-tabs .tab, #proc-tabs .tab')) {
    tab.title = tab.textContent.trim();
  }
  const resultScene = element('div', 'workspace-result-scene');
  const resultCorner = element('div', 'workspace-corner');
  const resultRows = element('div', 'workspace-result-corner-rows');
  const resultExtras = element('div', 'workspace-result-extras');
  resultExtras.id = 'result-corner-extras';
  resultExtras.append(byId('mirror-h'), byId('mirror-v'),
    result.querySelector('[data-zoom="raw"]'), result.querySelector('[data-zoom="proc"]'));
  const resultEarthshine = checkIcon('region-earthshine', 'earthshine', '模拟图像地照');
  resultEarthshine.id = 'result-corner-earthshine';
  const resultHi = byId('disk-generate-full');
  const resultToolsToggle = cornerToggle('模拟图像工具', resultExtras, resultEarthshine, resultHi);
  const resultSaveTools = element('div', 'workspace-result-save-tools');
  resultSaveTools.append(
    resultToolsToggle.button,
    toolIcon('sel-sync-last', 'focus', '同步选框到此视场'),
    checkIcon('download-annotated', 'terrain', '模拟图像保存地貌'),
    resultEarthshine,
    resultHi,
    cornerPopup('download', '保存当前模拟图像', byId('region-save-bar'), undefined, {beside: 'right'}),
  );
  resultRows.append(resultExtras, resultSaveTools);
  resultCorner.append(resultRows);
  for (const id of ['disk-save-bar', 'region-save-bar']) {
    const form = byId(id);
    const checkboxes = [...form.querySelectorAll(':scope > label:has(input[type="checkbox"])')];
    const flags = element('div', 'workspace-save-flags');
    checkboxes[0].before(flags);
    flags.append(...checkboxes);
  }
  const saveOutput = element('div', 'workspace-save-output');
  const saveResolution = byId('disk-preset').closest('label');
  saveResolution.before(saveOutput);
  saveOutput.append(saveResolution, byId('disk-format').closest('label'), byId('disk-scale'));
  const regionOutput = element('div', 'workspace-save-output');
  const regionResolution = byId('out-ref').closest('label');
  regionResolution.classList.add('workspace-region-resolution');
  const regionPick = element('span', 'workspace-region-pick');
  regionPick.append(byId('out-ref'), byId('out-px').closest('.preview-resolution-control'));
  regionResolution.append(regionPick);
  regionResolution.before(regionOutput);
  regionOutput.append(regionResolution, byId('save-format').closest('label'), byId('save-info'));
  const rawView = byId('body-raw');
  rawView.before(resultScene);
  resultScene.append(rawView, byId('body-proc'), resultCorner);
  for (const [attribute, name, label] of [['out', 'minus', '缩小'], ['in', 'expand', '放大'], ['fit', 'fit', '适应窗口']]) {
    for (const button of viewsGrid.querySelectorAll(`[data-zoom-${attribute}]`)) icon(button, name, label);
  }
  for (const [bodyId, canvasId] of [['body-raw', 'raw'], ['body-proc', 'result']]) {
    const empty = element('span', 'workspace-empty-image', '框选月面后生成模拟');
    byId(bodyId).append(empty);
    new MutationObserver(() => {
      empty.hidden = Boolean(canvasId === 'raw' ? state.rawImage : state.resultImage);
    }).observe(byId(canvasId), {attributes: true, attributeFilter: ['width', 'height']});
  }
  for (const id of ['result-info', 'magnify-info']) {
    const readout = byId(id);
    new MutationObserver(() => { readout.title = readout.textContent; })
      .observe(readout, {childList: true, characterData: true, subtree: true});
  }

  function paintRange(input) {
    const min = Number(input.min || 0), max = Number(input.max || 100);
    const fraction = min === max ? 0 : (input.valueAsNumber - min) / (max - min);
    input.style.setProperty('--workspace-range', (100 * fraction).toFixed(2) + '%');
  }
  for (const input of document.querySelectorAll('input[type="range"]')) {
    paintRange(input);
    input.addEventListener('input', () => queueMicrotask(() => paintRange(input)));
  }
  for (const [field, range] of [
    ['seeing-num', 'seeing'], ['sharpen-radius-num', 'sharpen-radius'],
    ['image-rotation-num', 'image-rotation'], ['sensor-color', 'saturation'],
  ]) {
    const sync = () => requestAnimationFrame(() => paintRange(byId(range)));
    byId(field).addEventListener('input', sync);
    byId(field).addEventListener('change', sync);
  }

  const simulation = byId('sim-panel');
  const simulationHead = simulation.querySelector('.pane-head');
  simulationHead.prepend(element('h3', 'workspace-popup-title', '模拟设置'));
  simulation.classList.add('pane', 'workspace-parameter-popup');
  const simulationButton = registerPopup(element('button', 'ghost mini', '模拟设置'), simulation, {
    anchor: result, beside: 'left', movable: true,
  });
  resultTitle.append(simulationButton);
  byId('light-advanced').querySelector('summary').textContent = '高级设置';
  byId('diffraction-row').before(byId('sharpen-method').closest('.slider-row'));

  const resultSettings = element('div', 'workspace-result-settings');
  resultSettings.setAttribute('role', 'group');
  resultSettings.setAttribute('aria-label', '模拟图像参数');
  resultTitle.after(resultSettings);
  const trainPanel = byId('train-panel');
  trainPanel.classList.add('pane', 'workspace-parameter-popup');
  trainPanel.setAttribute('aria-label', '望远镜模拟');
  const trainButton = element('button', 'ghost mini', '望远镜模拟');
  trainButton.type = 'button';
  resultSettings.append(registerPopup(trainButton, trainPanel, {anchor: result, beside: 'left', movable: true}));
  const procPanel = byId('proc-panel');
  const procTabs = byId('proc-image-tabs');
  procTabs.hidden = true;
  procPanel.classList.add('pane', 'workspace-parameter-popup');
  for (const tab of procTabs.querySelectorAll('button')) {
    const label = tab.textContent;
    const button = element('button', 'ghost mini', label);
    button.type = 'button';
    resultSettings.append(registerPopup(button, procPanel, {
      anchor: result, beside: 'left', movable: true,
      onOpen: () => { procPanel.setAttribute('aria-label', label + '参数'); setProcImageTab(tab.dataset.image); },
    }));
  }
  const labPanel = byId('lab-light-panel');
  const labLight = iconButton('lighting', '光照实验室');
  labLight.id = 'lab-light-open';
  labLight.setAttribute('aria-haspopup', 'dialog');
  labPanel.setAttribute('role', 'dialog');
  labPanel.setAttribute('aria-label', '光照实验室');
  registerPopup(labLight, labPanel, {below: true, movable: true});
  const labClose = iconButton('close', '关闭光照实验室');
  labClose.addEventListener('click', () => closePopup(true));
  labPanel.querySelector('.workspace-popup-drag').append(labClose);
  byId('lab-light-fallback').remove();

  const scale = element('div', 'workspace-result-scale');
  scale.title = '物理分辨率';
  const scalePreset = element('select');
  scalePreset.id = 'result-kmpx-preset';
  scalePreset.setAttribute('aria-label', '物理分辨率档位');
  const scaleInput = element('input');
  scaleInput.id = 'result-kmpx';
  scaleInput.type = 'number';
  scaleInput.step = 'any';
  scaleInput.setAttribute('aria-label', '物理分辨率 km/px');
  scale.append(labLight, scalePreset, scaleInput);
  resultSettings.append(scale);
  events.closest('.panes').replaceWith(events);
  events.classList.add('workspace-event-dock');

  for (const [id, name, label] of [
    ['disk-mirror-h', 'horizontal', '水平镜像'],
    ['disk-mirror-v', 'vertical', '垂直镜像'],
    ['mirror-h', 'horizontal', '结果水平镜像'],
    ['mirror-v', 'vertical', '结果垂直镜像'],
    ['mesh-reset', 'reset', '复位选框'],
    ['measure-tool', 'measure', '测量工具'],
    ['events-start-sync', 'clockwise', '同步开始时间'],
    ['events-end-sync', 'clockwise', '同步结束时间'],
    ['settings-load', 'folder', '导入设置文件'],
    ['settings-save', 'download', '导出设置文件'],
  ]) toolIcon(id, name, label);
  byId('settings-default').textContent = '设为默认';

  const satellite = byId('label-satellite');
  const satelliteRow = element('div', 'workspace-annotation-field');
  satellite.before(satelliteRow);
  satelliteRow.append(element('span', '', '卫星坑名称写法'), satellite);
  const outlineStyle = byId('outline-style');
  const lineStyle = element('label', 'check inline', '线型');
  outlineStyle.closest('label').after(lineStyle);
  lineStyle.append(outlineStyle);
  const labelControls = byId('label-controls');
  for (const fields of [
    ['label-focus', 'manual-clear', 'temporary-clear'],
    ['label-lock', 'label-overlap'],
    ['label-terminator-controls'],
    ['label-refresh-font', 'label-font', 'label-crater-emphasis', 'label-colour', 'text-color', 'text-stroke', 'text-bold', 'marker-stroke'],
    ['label-language', 'label-satellites', satelliteRow, 'label-crater-suffix', 'label-region'],
    ['outline-color', lineStyle, 'label-outline', 'label-text-follow', 'label-linear-outline', 'label-mountain-outline', 'label-round-outline'],
  ]) {
    const section = element('div', 'workspace-label-section');
    if (fields.includes('temporary-clear')) section.classList.add('workspace-label-actions');
    for (const field of fields) {
      const node = typeof field === 'string' ? byId(field) : field;
      section.append(node.closest('label') || node);
    }
    labelControls.append(section);
  }

  const annotationToggles = [];
  for (const [selector, allId, heading] of [
    ['.class-row', 'classes-all', '地貌分类'], ['.mark-row', 'marks-all', '几何标注'],
  ]) {
    const column = labelBar.querySelector(selector);
    const columnHead = element('div', 'workspace-annotation-heading workspace-annotation-column-title');
    columnHead.append(element('h3', '', heading), byId(allId));
    const drawer = element('div', 'workspace-annotation-sidebar workspace-annotation-legend');
    drawer.id = `${allId}-drawer`;
    const body = element('div', 'workspace-annotation-body');
    body.append(column);
    drawer.append(columnHead, body);
    const toggle = element('button', 'ghost mini', heading);
    toggle.type = 'button';
    toggle.setAttribute('aria-controls', drawer.id);
    const setOpen = open => {
      drawer.hidden = !open;
      toggle.setAttribute('aria-expanded', String(open));
    };
    setOpen(false);
    toggle.addEventListener('click', () => setOpen(drawer.hidden));
    search.before(toggle);
    annotationToggles.push({drawer, toggle, setOpen, heading: columnHead});
  }
  function setAnnotationToolbarExpanded(expanded) {
    for (const control of [labelReset, density, shadow, diameter, halo, earthshine, measureButton, annotationTools]) {
      control.hidden = !expanded;
    }
    (expanded ? annotationTools : annotationControls).append(annotationFold);
    annotationControls.classList.toggle('workspace-annotation-minimized', !expanded);
    annotationFold.setAttribute('aria-expanded', String(expanded));
    icon(annotationFold, expanded ? 'previous' : 'next', expanded ? '收起标注工具栏' : '展开标注工具栏');
    if (!expanded) {
      setLabelControls(false);
      for (const entry of annotationToggles) entry.setOpen(false);
    }
  }
  annotationFold.addEventListener('click', () => setAnnotationToolbarExpanded(annotationTools.hidden));
  setAnnotationToolbarExpanded(false);

  const observer = left.querySelector('.group');
  const observerTitle = observer.querySelector('h2');
  const coordinates = observer.querySelector('.grid2:not(.time-row)');
  coordinates.classList.add('workspace-observer-coordinates');
  coordinates.append(byId('tz').closest('label'));
  byId('settings-name').placeholder = '配置名';
  const timeDock = element('div', 'workspace-time-dock');
  const timeFields = element('div', 'workspace-time-fields');
  const timeSteps = element('div', 'workspace-time-steps');
  const when = byId('when');
  const timeRow = when.closest('.time-row');
  when.hidden = true;
  timeDock.setAttribute('role', 'group');
  timeDock.setAttribute('aria-label', '观测日期时间');

  const timeParts = [
    {label: '年', unit: 'y', digits: 4, min: 1, max: 9999},
    {label: '月', unit: 'M', digits: 2, min: 1, max: 12},
    {label: '日', unit: 'd', digits: 2, min: 1, max: 31},
    {label: '时', unit: 'h', digits: 2, min: 0, max: 23},
    {label: '分', unit: 'm', digits: 2, min: 0, max: 59},
    {label: '秒', unit: 's', digits: 2, min: 0, max: 59},
  ];
  function readTimeParts() {
    const [year, month, day, hour, minute, second = '00'] = (when.value || wallClockNow()).split(/[-T:]/);
    return [year, month, day, hour, minute, second.slice(0, 2)];
  }
  function syncTimeParts() {
    const values = readTimeParts();
    timeParts.forEach((part, index) => { part.input.value = values[index]; });
  }
  function commitTimePart(part, index) {
    const values = readTimeParts();
    const text = part.input.value.trim();
    if (!/^\d+$/.test(text)) {
      syncTimeParts();
      return;
    }
    let value = Math.max(part.min, Math.min(part.max, Number(text)));
    if (index < 2) {
      const difference = value - Number(values[index]);
      if (difference) stepObservationTime(part.unit, difference);
    } else {
      if (index === 2) {
        const [year, month] = values;
        const end = new Date(`${year}-${month}-01T00:00:00Z`);
        end.setUTCMonth(end.getUTCMonth() + 1, 0);
        value = Math.min(value, end.getUTCDate());
      }
      values[index] = String(value).padStart(2, '0');
      setWhenField(`${values.slice(0, 3).join('-')}T${values.slice(3).join(':')}`);
    }
    syncTimeParts();
  }
  timeParts.forEach((part, index) => {
    const segment = element('div', 'workspace-time-segment');
    const input = element('input');
    part.input = input;
    input.type = 'text';
    input.inputMode = 'numeric';
    input.maxLength = part.digits;
    input.setAttribute('aria-label', part.label);
    input.addEventListener('focus', () => input.select());
    input.addEventListener('change', () => commitTimePart(part, index));
    input.addEventListener('keydown', event => {
      if (event.key === 'Enter') {
        event.preventDefault();
        input.blur();
      } else if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
        event.preventDefault();
        stepObservationTime(part.unit, event.key === 'ArrowUp' ? 1 : -1);
        input.select();
      }
    });
    const up = iconButton('up', '增加' + part.label);
    const down = iconButton('down', '减少' + part.label);
    up.addEventListener('click', () => stepObservationTime(part.unit, 1));
    down.addEventListener('click', () => stepObservationTime(part.unit, -1));
    segment.append(up, input, down);
    timeFields.append(segment);
  });
  timeSteps.setAttribute('role', 'group');
  timeSteps.setAttribute('aria-label', '时间步长');
  const nowButton = toolIcon('sync-now', 'clock', '此刻');
  nowButton.classList.remove('icon');
  for (const step of ['-1w', '-1d', '-1h', null, '+1h', '+1d', '+1w']) {
    if (!step) {
      timeSteps.append(nowButton);
      continue;
    }
    const button = element('button', 'ghost', step);
    button.type = 'button';
    button.addEventListener('click', () => stepObservationTime(step.slice(-1), Number(step.slice(0, -1))));
    timeSteps.append(button);
  }
  when.addEventListener('observation-time-changed', syncTimeParts);
  syncTimeParts();
  timeDock.append(timeFields, timeSteps, when);
  const timeHome = element('div', 'workspace-time-home');
  timeHome.append(timeDock);
  diskHud.append(timeHome);
  const restoreTime = installToolbarDrag(timeDock, '时间栏');
  const smallFloats = [restoreTime, installToolbarDrag(toolbar, '操作栏'), installToolbarDrag(statusPanel, '状态栏')];

  function installToolbarDrag(panel, name) {
    const grip = iconButton('grip', '拖动' + name + '，双击归位');
    grip.classList.add('workspace-grip');
    panel.prepend(grip);
    const anchor = element('div', 'workspace-toolbar-anchor');
    if (panel === statusPanel) anchor.classList.add('workspace-status-anchor');
    panel.before(anchor);
    let move = null;
    const resetPosition = () => {
      if (panel.parentElement !== anchor.parentElement || panel.previousElementSibling !== anchor) anchor.after(panel);
      panel.classList.remove('workspace-toolbar-floating');
      for (const key of ['left', 'top', 'width']) panel.style.removeProperty(key);
      for (const key of ['width', 'height', 'display']) anchor.style.removeProperty(key);
    };
    const place = (x, y) => {
      const rect = panel.getBoundingClientRect();
      panel.style.left = Math.max(4, Math.min(x, window.innerWidth - rect.width - 4)) + 'px';
      panel.style.top = Math.max(4, Math.min(y, window.innerHeight - rect.height - 4)) + 'px';
    };
    grip.addEventListener('pointerdown', event => {
      if (event.button !== 0) return;
      const rect = panel.getBoundingClientRect();
      move = { id: event.pointerId, rect, x: event.clientX, y: event.clientY };
      grip.focus({preventScroll: true});
      grip.setPointerCapture(event.pointerId);
      event.preventDefault();
    });
    grip.addEventListener('pointermove', event => {
      if (move?.id !== event.pointerId) return;
      const dx = event.clientX - move.x, dy = event.clientY - move.y;
      if (!panel.classList.contains('workspace-toolbar-floating')) {
        if (Math.hypot(dx, dy) < 4) return;
        // Retain the slot and capture when moving the existing control to the overlay.
        anchor.style.height = move.rect.height + 'px';
        anchor.style.width = move.rect.width + 'px';
        anchor.style.display = 'block';
        panel.style.width = move.rect.width + 'px';
        controlsLayer.append(panel);
        panel.classList.add('workspace-toolbar-floating');
        grip.setPointerCapture(event.pointerId);
      }
      place(move.rect.left + dx, move.rect.top + dy);
    });
    for (const type of ['pointerup', 'pointercancel']) {
      grip.addEventListener(type, () => { move = null; });
    }
    grip.addEventListener('dblclick', resetPosition);
    grip.addEventListener('keydown', event => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        resetPosition();
      }
    });
    window.addEventListener('resize', () => {
      if (panel.classList.contains('workspace-toolbar-floating')) {
        const {left, top} = panel.getBoundingClientRect();
        place(left, top);
      }
    });
    return resetPosition;
  }
  timeRow.remove();
  const observerBody = element('div', 'workspace-observer-body');
  observerBody.append(coordinates, observer.querySelector('.settings-row'));
  observer.append(observerBody);

  const lunar = left.querySelector('.group.grow');
  const moonInfo = byId('moon-info');
  const lunarBody = element('div', 'workspace-lunar-body');
  const riseSet = element('dl', 'readout workspace-rise-set');
  riseSet.setAttribute('aria-label', '月出、中天与月落');
  const phaseStrip = byId('disk-strip');
  const phaseFacts = byId('phase-facts');
  const age = element('dd');
  age.append(byId('phase-age'));
  phaseFacts.prepend(readoutTerm('月龄', 'Age'), age);
  const colongitude = byId('phase-colong');
  byId('phase-diameter').closest('dd').after(colongitude.previousElementSibling, colongitude);
  for (const term of [...phaseFacts.querySelectorAll(':scope > dt')]) {
    const row = element('div', 'workspace-metric');
    const value = term.nextElementSibling;
    term.before(row);
    row.append(term, value);
  }
  byId('phase-name').after(element('span', 'workspace-phase-english'));
  const lunarOverview = element('div', 'workspace-lunar-overview');
  lunarOverview.append(phaseStrip, phaseFacts);
  let readout = moonInfo;
  for (const term of [...moonInfo.querySelectorAll(':scope > dt')]) {
    const value = term.nextElementSibling;
    const row = element('div', 'workspace-readout-row');
    if (value.id === 'mi-rise') readout = riseSet;
    row.append(term, value);
    readout.append(row);
  }
  const lunarDetails = element('details', 'workspace-lunar-details');
  lunarDetails.open = false;
  const lunarSummary = element('summary');
  lunarSummary.append(element('span', 'zh', '详细信息'), element('span', 'en', 'Detailed readout'));
  lunarDetails.append(lunarSummary, moonInfo);
  const phaseEvents = element('div', 'workspace-phase-events');
  phaseEvents.id = 'moon-phase-events';
  lunarBody.append(lunarOverview, lunarDetails, riseSet, phaseEvents);
  lunar.append(lunarBody);
  const phaseCanvas = byId('phase-canvas');
  phaseCanvas.tabIndex = 0;
  phaseCanvas.setAttribute('role', 'button');
  phaseCanvas.setAttribute('aria-label', '保存月相示意图');
  phaseCanvas.addEventListener('keydown', event => {
    if (event.key !== 'Enter' && event.key !== ' ') return;
    event.preventDefault();
    phaseCanvas.click();
  });

  function readoutTerm(zh, en) {
    const term = element('dt');
    term.append(element('span', 'zh', zh), element('span', 'en', en));
    return term;
  }

  // Older layouts used slot 3 for the now-removed settings column.
  const dockList = [left, full, null, null, events];
  const restoreDock = index => index === 3 ? events : dockList[index];
  for (const [name, dock] of Object.entries(docks)) {
    dock.classList.add('workspace-dock');
    dock.dataset.dock = name;
  }
  function panelHeader(panel, child) {
    const heading = element('div', 'workspace-heading');
    panel.prepend(heading);
    heading.append(child);
    return heading;
  }

  function floatingLayer(item) {
    return item.annotation ? annotationLayer : layer;
  }

  function installPanel(id, label, panel, heading, {permanentFloat = false, annotation = false} = {}) {
    heading.classList.add('workspace-heading');
    panel.dataset.workspacePanel = id;
    const item = {
      id, label, panel, permanentFloat, annotation,
      home: panel.parentElement, defaultDock: panel.parentElement, index: 0,
    };
    panels.set(id, item);
    panel.addEventListener('pointerdown', () => raise(item), {capture: true});
    heading.addEventListener('pointerdown', event => {
      if (!event.target.closest('button, input, label, select, a, summary, .workspace-menu')) startDrag(event, item);
    });
    if (permanentFloat) {
      floatingLayer(item).append(panel);
      installResizeHandles(item);
    }
    if (annotation) {
      paintPanel(item);
      return item;
    }

    const fold = iconButton('minus', '折叠' + label);
    fold.dataset.workspaceFold = '';
    const front = iconButton('layerTop', '置顶' + label);
    const actions = element('span', 'workspace-panel-actions');
    actions.append(fold, front);
    heading.append(actions);
    Object.assign(item, {fold, front});
    fold.addEventListener('click', () => {
      item.collapsed = !item.collapsed;
      closePopup();
      paintPanel(item);
      if (panel.parentElement === floatingLayer(item) && item.placed) position(item, item.x, item.y);
      requestAnimationFrame(fitAll);
      save();
    });
    if (permanentFloat) {
      const reset = iconButton('float', '复位' + label + '窗口位置和大小');
      actions.append(reset);
      reset.addEventListener('click', () => {
        item.placed = false;
        item.width = item.height = undefined;
        for (const property of ['left', 'top', 'width', 'height']) panel.style.removeProperty(property);
        if (compactState) {
          compactState.detached.delete(item);
          syncCompactPreviews();
        } else {
          placePagePreviews();
          paintPanel(item);
          placeDefaultFloats();
        }
        requestAnimationFrame(fitAll);
        save();
      });
    }
    front.addEventListener('click', () => {
      item.onTop = !item.onTop;
      raise(item);
      paintPanel(item);
      save();
    });
    if (!permanentFloat) installDockActions(item, actions);
    paintPanel(item);
    return item;
  }

  function installResizeHandles(item) {
    item.panel.classList.add('workspace-resizable');
    for (const edges of ['n', 'e', 's', 'w', 'nw', 'ne', 'sw', 'se']) {
      const handle = element('span', 'workspace-resize');
      handle.dataset.edges = edges;
      handle.setAttribute('aria-hidden', 'true');
      handle.addEventListener('pointerdown', event => startDrag(event, item.popup ? activePopup.window : item, edges));
      item.panel.append(handle);
    }
  }

  function installDockActions(item, actions) {
    const {panel, label, front} = item;
    const menuWrap = element('div', 'workspace-menu-wrap');
    const menu = element('div', 'workspace-menu');
    menu.hidden = true;
    menu.setAttribute('role', 'group');
    menu.setAttribute('aria-label', '移动' + label);
    const float = iconButton('float', '浮动' + label);
    const move = iconButton('more', '移动' + label);
    move.setAttribute('aria-expanded', 'false');
    menuWrap.append(move, menu);
    front.before(float);
    actions.append(menuWrap);
    Object.assign(item, {float, move, menu});
    const targetList = [['up', '上移一位'], ['down', '下移一位'],
      ...Object.entries(dockNames).map(([key, name]) => [key, '停靠到' + name])];
    for (const [target, name] of targetList) {
      const button = element('button', 'ghost', name);
      button.type = 'button';
      button.dataset.targetDock = target;
      menu.append(button);
      button.addEventListener('click', () => {
        const current = panel.parentElement;
        const destination = target === 'up' || target === 'down' ? current : docks[target];
        const siblings = [...current.children].filter(child => child.dataset.workspacePanel);
        const index = siblings.indexOf(panel);
        const before = target === 'up' ? siblings[index - 1]
          : target === 'down' ? siblings[index + 2] : null;
        moveTo(item, destination, before);
        move.focus({preventScroll: true});
      });
    }

    float.addEventListener('click', () => {
      if (panel.parentElement === layer) {
        moveTo(item, item.home, item.home.children[item.index]);
      } else {
        const bounds = panel.getBoundingClientRect();
        item.home = panel.parentElement;
        item.index = Array.from(item.home.children).indexOf(panel);
        floatPanel(item, bounds.left + 12, bounds.top + 12);
        save();
        setStatus(item.label + '已浮动，可拖动标题移动');
      }
      float.focus({preventScroll: true});
    });
    move.addEventListener('click', () => {
      const wasOpen = activeMenu === item;
      closeMenu();
      if (wasOpen) return;
      const current = panel.parentElement;
      const choices = menu.querySelectorAll('button');
      const siblings = [...current.children].filter(child => child.dataset.workspacePanel);
      const index = siblings.indexOf(panel);
      choices[0].disabled = current === layer || index === 0;
      choices[1].disabled = current === layer || index === siblings.length - 1;
      for (const choice of [...choices].slice(2)) {
        const destination = docks[choice.dataset.targetDock];
        choice.disabled = destination === current || panel.contains(destination);
      }
      menu.hidden = false;
      move.setAttribute('aria-expanded', 'true');
      activeMenu = item;
      positionMenu(item);
      menu.querySelector('button:enabled')?.focus({preventScroll: true});
    });

  }

  installPanel('observer', '观测信息', observer, observerTitle);
  installPanel('moon', '月球信息', lunar, lunar.querySelector('.moon-head'));
  installPanel('disk', '全月面', disk, diskTitle);
  const diskTitleActions = element('div', 'workspace-disk-title-actions');
  const diskPanelActions = diskTitle.querySelector('.workspace-panel-actions');
  diskTitleActions.append(cameraTools, diskPanelActions);
  diskTitle.append(diskTitleActions);
  installTitleOverflow(diskTitle, 'disk', hasTouch ? 655 : 625,
    [panTool, previewSettingsButton, diskSaveButton, cameraTools, diskPanelActions], hasTouch ? [touchNew] : []);
  const compactPreviews = [
    installPanel('live', '实时特写', live, liveTitle, {permanentFloat: true}),
    installPanel('result', '模拟图像', result, resultTitle, {permanentFloat: true}),
  ];
  installPanel('events', '事件预报', byId('proc-panel-side'), panelHeader(byId('proc-panel-side'), byId('proc-tabs')));
  const annotationPanels = [
    installPanel('annotation-format', '地貌标注设置', labelBar, labelHeading, {permanentFloat: true, annotation: true}),
    ...annotationToggles.map(({drawer, heading}) => installPanel(drawer.id, heading.querySelector('h3').textContent,
      drawer, heading, {permanentFloat: true, annotation: true})),
  ];

  const defaultOrder = [...panels.values()];
  const compactViews = element('div', 'workspace-compact-views');
  compactViews.hidden = true;
  events.prepend(compactViews);
  let compactState = null;

  for (const item of compactPreviews) {
    const button = iconButton('float', '浮动' + item.label);
    button.hidden = true;
    item.front.before(button);
    item.compactToggle = button;
    button.addEventListener('click', () => {
      if (item.panel.parentElement === compactViews) {
        detachCompactPreview(item, item.panel.getBoundingClientRect());
        save();
      } else {
        compactState.detached.delete(item);
        syncCompactPreviews();
      }
      if (!button.hidden) button.focus({preventScroll: true});
    });
  }

  const resultPanel = panels.get('result');
  installTitleOverflow(resultTitle, 'result', 265,
    [simulationButton, resultPanel.compactToggle, resultPanel.front]);

  function placePagePreviews() {
    if (compactState) return;
    for (const item of compactPreviews) {
      const parent = phoneLayout.matches ? floatSlots.get(item.id) : layer;
      if (item.panel.parentElement === parent) continue;
      parent.append(item.panel);
      paintPanel(item);
      if (parent === layer && item.placed) position(item, item.x, item.y);
    }
  }

  function setSimpleMode(enabled) {
    if (enabled === Boolean(compactState)) return;
    const forecast = panels.get('events');
    closeMenu();
    closePopup();
    if (enabled) {
      compactState = {
        labels: !annotationTools.hidden,
        details: lunarDetails.open,
        forecast: forecast.collapsed,
        detached: new Set(),
      };
      setAnnotationToolbarExpanded(false);
      lunarDetails.open = false;
      forecast.collapsed = true;
      compactViews.hidden = false;
      syncCompactPreviews();
      restoreTime();
      scene.append(timeHome);
    } else {
      const previous = compactState;
      compactState = null;
      placePagePreviews();
      for (const item of compactPreviews) paintPanel(item);
      setAnnotationToolbarExpanded(previous.labels);
      lunarDetails.open = previous.details;
      forecast.collapsed = previous.forecast;
      compactViews.hidden = true;
      layout.classList.remove('workspace-previews-docked');
      restoreTime();
      diskHud.append(timeHome);
    }
    layout.classList.toggle('workspace-simple-mode', enabled);
    simple.setAttribute('aria-pressed', String(enabled));
    paintPanel(forecast);
    requestAnimationFrame(() => { placeDefaultFloats(); fitAll(); centreDisk(); });
  }
  function compactDockAvailable() {
    return !(window.innerWidth > 1100 && rightIsHidden() && byId('col-right').contains(events));
  }

  function syncCompactPreviews() {
    if (!compactState) return;
    const available = compactDockAvailable();
    for (const item of compactPreviews) {
      const docked = available && !compactState.detached.has(item);
      const parent = docked ? compactViews : layer;
      if (item.panel.parentElement !== parent) {
        if (docked) {
          const next = compactPreviews.slice(compactPreviews.indexOf(item) + 1)
            .find(preview => preview.panel.parentElement === compactViews);
          parent.insertBefore(item.panel, next?.panel || null);
        } else parent.append(item.panel);
      }
      paintPanel(item);
      if (!docked && item.placed) position(item, item.x, item.y);
    }
    updateCompactFloatAnchors();
    placeDefaultFloats();
  }

  function updateCompactFloatAnchors() {
    layout.classList.toggle('workspace-previews-docked',
      compactPreviews.every(item => item.panel.parentElement === compactViews || item.placed));
  }

  function detachCompactPreview(item, bounds) {
    compactState.detached.add(item);
    item.placed = true;
    item.width = bounds.width;
    if (!item.collapsed) item.height = bounds.height;
    floatPanel(item, bounds.left, bounds.top);
    updateCompactFloatAnchors();
  }

  layout.addEventListener('workspace-right-column-change', syncCompactPreviews);
  simple.addEventListener('click', () => setSimpleMode(!compactState));
  const menuLayer = element('div', 'workspace-menu-layer');
  layout.after(menuLayer);

  function paintPanel(item) {
    const floating = item.panel.parentElement === floatingLayer(item);
    item.panel.classList.toggle('workspace-collapsed', !!item.collapsed);
    item.panel.classList.toggle('workspace-floating', floating);
    if (item.permanentFloat) paintFloatSize(item);
    if (item.annotation) return;
    icon(item.fold, item.collapsed ? 'expand' : 'minus', (item.collapsed ? '展开' : '折叠') + item.label);
    if (!item.permanentFloat) {
      icon(item.float, floating ? 'dock' : 'float', (floating ? '放回停靠栏：' : '浮动') + item.label);
    }
    if (item.compactToggle) {
      item.compactToggle.hidden = !compactState || !compactDockAvailable();
      icon(item.compactToggle, floating ? 'dock' : 'float',
        (floating ? '放回简洁模式侧栏：' : '浮动') + item.label);
    }
    item.front.hidden = !floating;
    item.front.title = (item.onTop ? '取消置顶' : '置顶') + item.label;
    item.front.setAttribute('aria-label', item.front.title);
    item.front.setAttribute('aria-pressed', String(!!item.onTop));
    item.fold.setAttribute('aria-expanded', String(!item.collapsed));
  }

  function paintFloatSize(item) {
    item.panel.classList.toggle('workspace-follows-slot', !item.placed);
    const preview = item.id === 'live' || item.id === 'result';
    item.panel.style.width = item.collapsed && preview ? ''
      : item.width ? item.width + 'px' : '';
    item.panel.style.height = !item.collapsed && item.height ? item.height + 'px' : '';
  }

  function position(item, x, y, clamp = true) {
    if (clamp) {
      const inset = 5;
      x = Math.max(inset, Math.min(x, document.documentElement.clientWidth - item.panel.offsetWidth - inset));
      y = Math.max(inset, Math.min(y, document.documentElement.clientHeight - item.panel.offsetHeight - inset));
    }
    item.x = x;
    item.y = y;
    item.panel.style.left = item.x + 'px';
    item.panel.style.top = item.y + 'px';
  }

  function raise(item) {
    if (item.panel.parentElement !== floatingLayer(item)) return;
    item.panel.style.setProperty('--workspace-window-order', String(++topLayer));
    item.panel.classList.toggle('workspace-on-top', !!item.onTop);
  }

  function unobstructedDiskFrame(frame) {
    const diskFloats = disk.parentElement === layer;
    const order = panel => Number(getComputedStyle(panel).zIndex) || 0;
    const diskOrder = diskFloats ? order(disk) : 0;
    const blockers = [live, result].filter(panel => panel.parentElement === layer && !panel.hidden
      && (!diskFloats || order(panel) > diskOrder
        || (order(panel) === diskOrder && Boolean(disk.compareDocumentPosition(panel) & Node.DOCUMENT_POSITION_FOLLOWING))));
    const obstacles = blockers.map(panel => panel.getBoundingClientRect()).map(box => ({
      left: Math.max(frame.left, box.left), right: Math.min(frame.right, box.right),
      top: Math.max(frame.top, box.top), bottom: Math.min(frame.bottom, box.bottom),
    })).filter(box => box.left < box.right && box.top < box.bottom);
    if (!obstacles.length) return frame;

    // A largest clear rectangle can only end at a viewport or window edge.
    const xs = [frame.left, frame.right, ...obstacles.flatMap(box => [box.left, box.right])].sort((a, b) => a - b);
    const ys = [frame.top, frame.bottom, ...obstacles.flatMap(box => [box.top, box.bottom])].sort((a, b) => a - b);
    let best = null;
    let largest = 0;
    for (const left of xs) for (const right of xs) {
      const width = right - left;
      if (width <= 0 || width < largest) continue;
      for (const top of ys) for (const bottom of ys) {
        const height = bottom - top;
        const size = Math.min(width, height);
        if (size <= 0 || size < largest || (size === largest && width * height <= best.width * best.height)) continue;
        if (obstacles.some(box => left < box.right && right > box.left && top < box.bottom && bottom > box.top)) continue;
        best = {left, top, width, height};
        largest = size;
      }
    }
    return best || frame;
  }

  function floatPanel(item, x, y) {
    floatingLayer(item).append(item.panel);
    paintPanel(item);
    position(item, x, y);
    raise(item);
  }

  function placeDefaultFloats() {
    for (const [id, slot] of floatSlots) {
      const item = panels.get(id);
      if (item.placed || item.panel.parentElement !== layer) continue;
      const bounds = slot.getBoundingClientRect();
      if (!bounds.width || !bounds.height) continue;
      item.width = bounds.width;
      item.height = bounds.height;
      paintFloatSize(item);
      position(item, bounds.left, bounds.top, false);
    }
    placeAnnotationFloats();
  }

  function placeAnnotationFloats() {
    const toolbar = canvasTools.getBoundingClientRect();
    if (!toolbar.width) return;
    const edge = 5;
    const gap = 6;
    const maxX = document.documentElement.clientWidth - edge;
    const maxY = Math.min(document.documentElement.clientHeight - edge, diskHud.getBoundingClientRect().top - edge);
    const visible = annotationPanels.filter(item => !item.panel.hidden);
    const following = visible.filter(item => !item.placed);
    const width = following.reduce((sum, item) => sum + item.panel.offsetWidth + gap, -gap);
    const start = Math.max(edge, Math.min(annotationControls.getBoundingClientRect().left, maxX - width));
    let x = start;
    let y = Math.max(edge, Math.min(toolbar.bottom + gap, maxY - 120));
    let rowHeight = 0;
    for (const item of visible) {
      if (item.placed) {
        position(item, item.x, item.y);
        continue;
      }
      const panelWidth = item.panel.offsetWidth;
      if (x > start && x + panelWidth > maxX) {
        x = start;
        y += rowHeight + gap;
        rowHeight = 0;
      }
      item.panel.style.setProperty('--workspace-annotation-available', `${Math.max(72, maxY - y)}px`);
      position(item, x, y, false);
      rowHeight = Math.max(rowHeight, item.panel.offsetHeight);
      x += panelWidth + gap;
    }
  }

  function dockPanel(item, dock, before) {
    if (item.panel.contains(dock)) return;
    closeMenu();
    dock.insertBefore(item.panel, before || null);
    item.home = dock;
    for (const property of ['left', 'top', 'z-index', 'width', 'height']) item.panel.style.removeProperty(property);
    paintPanel(item);
    placeDefaultFloats();
  }

  function moveTo(item, dock, before = null) {
    dockPanel(item, dock, before);
    save();
    setStatus(item.label + '位置已更新');
  }

  function positionMenu(item) {
    menuLayer.append(item.menu);
    const rect = item.move.getBoundingClientRect();
    const height = item.menu.offsetHeight;
    item.menu.style.top = (rect.bottom + height < window.innerHeight ? rect.bottom + 3 : rect.top - height - 3) + 'px';
    item.menu.style.left = Math.max(4, rect.right - item.menu.offsetWidth) + 'px';
  }

  function closeMenu(focus = false) {
    if (!activeMenu) return;
    const {menu, move} = activeMenu;
    menu.hidden = true;
    move.setAttribute('aria-expanded', 'false');
    if (focus) move.focus({preventScroll: true});
    activeMenu = null;
  }

  function dropTarget(destination) {
    gesture.destination?.classList.remove('workspace-drop-target');
    gesture.destination = destination;
    destination?.classList.add('workspace-drop-target');
  }

  function startDrag(event, item, edges = '') {
    if (!event.isPrimary || event.button !== 0 || gesture || floatAnchors.contains(item.panel)) return;
    // A phone swipe over a docked preview should scroll. Its float button
    // still detaches it for dragging and resizing.
    if (event.pointerType === 'touch' && phoneLayout.matches && item.panel.parentElement === compactViews) return;
    event.preventDefault();
    window.getSelection()?.removeAllRanges();
    document.documentElement.classList.add('workspace-window-gesture');
    closeMenu();
    if (!item.popup) closePopup();
    const compactOrigin = item.panel.parentElement === compactViews
      ? {placed: item.placed, x: item.x, y: item.y, width: item.width, height: item.height}
      : null;
    gesture = {item, edges, pointer: event.pointerId, x: event.clientX, y: event.clientY,
      bounds: item.panel.getBoundingClientRect(), placed: item.placed,
      destination: null, active: false, compactOrigin};
    layer.setPointerCapture(event.pointerId);
  }

  function resizePanel(item, bounds, edges, dx, dy) {
    const inset = 5;
    const maxX = document.documentElement.clientWidth - inset;
    const maxY = document.documentElement.clientHeight - inset;
    const minWidth = Math.min(parseFloat(getComputedStyle(item.panel).minWidth), bounds.width);
    const minHeight = Math.min(parseFloat(getComputedStyle(item.panel).minHeight), bounds.height);
    let {left, right, top, bottom} = bounds;
    if (edges.includes('w')) left = Math.max(inset, Math.min(right - minWidth, left + dx));
    if (edges.includes('e')) right = Math.min(maxX, Math.max(left + minWidth, right + dx));
    if (edges.includes('n')) top = Math.max(inset, Math.min(bottom - minHeight, top + dy));
    if (edges.includes('s')) bottom = Math.min(maxY, Math.max(top + minHeight, bottom + dy));
    item.width = right - left;
    item.height = bottom - top;
    paintFloatSize(item);
    position(item, left, top);
  }

  function dragPanel(event) {
    if (event.pointerId !== gesture?.pointer) return;
    const dx = event.clientX - gesture.x;
    const dy = event.clientY - gesture.y;
    const {item, edges, bounds} = gesture;
    if (!gesture.active && Math.hypot(dx, dy) < 5) return;
    gesture.active = true;
    if (item.panel.parentElement === compactViews) detachCompactPreview(item, bounds);
    if ((item.permanentFloat || item.popup) && !item.placed) {
      item.placed = true;
      paintFloatSize(item);
    }
    if (edges) {
      resizePanel(item, bounds, edges, dx, dy);
      return;
    }
    if (item.popup || item.panel.parentElement === floatingLayer(item)) {
      position(item, bounds.left + dx, bounds.top + dy);
      if (item.id === 'disk') placeDefaultFloats();
      return;
    }
    item.panel.classList.add('workspace-dragging');
    const dock = document.elementFromPoint(event.clientX, event.clientY)?.closest('[data-dock]');
    dropTarget(dock && !item.panel.contains(dock) ? dock : null);
  }

  function finishDrag(event) {
    if (event.pointerId !== gesture?.pointer) return;
    const {item, edges, active, destination, bounds, placed, compactOrigin} = gesture;
    dropTarget(null);
    gesture = null;
    document.documentElement.classList.remove('workspace-window-gesture');
    item.panel.classList.remove('workspace-dragging');
    if (!active) return;
    if (item.popup) {
      if (event.type === 'pointerup') return;
      item.placed = !!placed;
      if (placed && edges) resizePanel(item, bounds, edges, 0, 0);
      else if (placed) position(item, bounds.left, bounds.top);
      else {
        item.width = item.height = undefined;
        paintFloatSize(item);
        if (activePopup?.window === item) positionPopup(activePopup);
      }
      return;
    }
    if (compactOrigin && compactState && event.type !== 'pointerup') {
      compactState.detached.delete(item);
      Object.assign(item, compactOrigin);
      syncCompactPreviews();
      return;
    }
    if (item.panel.parentElement === floatingLayer(item)) {
      if (event.type === 'pointerup') save();
      else if (item.permanentFloat && !placed) {
        item.placed = false;
        placeDefaultFloats();
      }
      else if (edges) resizePanel(item, bounds, edges, 0, 0);
      else position(item, bounds.left, bounds.top);
      return;
    }
    if (event.type !== 'pointerup' || !destination) return;
    const before = [...destination.children].find(node => {
      if (!node.dataset.workspacePanel || node === item.panel) return false;
      const rect = node.getBoundingClientRect();
      return event.clientY < rect.top + rect.height / 2;
    });
    moveTo(item, destination, before);
  }

  layer.addEventListener('pointermove', dragPanel);
  for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) layer.addEventListener(type, finishDrag);

  function save() {
    const columns = dockList.map(dock => dock ? [...dock.children].map(node => node.dataset.workspacePanel).filter(Boolean) : []);
    const states = Object.fromEntries([...panels.values()].map(item => [item.id, {
      collapsed: item.id === 'events' && compactState ? compactState.forecast : !!item.collapsed,
      onTop: !!item.onTop, floating: item.permanentFloat || item.panel.parentElement === layer,
      home: dockList.indexOf(item.home), index: item.index, x: item.x, y: item.y,
      width: item.width, height: item.height, placed: item.placed,
    }]));
    try {
      localStorage.setItem(storageKey, JSON.stringify({version: 7, columns, states}));
    } catch {
      // The workspace is usable with browser storage disabled.
    }
  }

  let saved;
  try { saved = JSON.parse(localStorage.getItem(storageKey)); } catch { saved = null; }
  if (Array.isArray(saved?.columns)) {
    saved.columns.forEach((column, index) => {
      const dock = restoreDock(index);
      if (!dock || !Array.isArray(column)) return;
      for (const id of column) {
        const item = panels.get(id);
        if (item && !item.permanentFloat && !item.panel.contains(dock)) {
          dock.append(item.panel);
          item.home = dock;
        }
      }
    });
    for (const item of defaultOrder) {
      const previous = saved.states?.[item.id];
      if (!previous) continue;
      item.collapsed = previous.collapsed === true;
      item.onTop = previous.onTop === true;
      item.panel.classList.toggle('workspace-on-top', item.onTop);
      if (item.permanentFloat) {
        item.placed = saved.version >= 5 ? previous.placed === true : previous.floating === true;
        if (item.placed) {
          if (Number.isFinite(previous.width) && previous.width > 0) item.width = previous.width;
          if (Number.isFinite(previous.height) && previous.height > 0) item.height = previous.height;
          floatPanel(item, Number.isFinite(previous.x) ? previous.x : 8, Number.isFinite(previous.y) ? previous.y : 55);
        }
      } else if (previous.floating === true) {
        const home = restoreDock(previous.home);
        item.home = home && !item.panel.contains(home) ? home : item.defaultDock;
        item.index = Number.isInteger(previous.index) ? previous.index : 0;
        floatPanel(item, Number.isFinite(previous.x) ? previous.x : 8, Number.isFinite(previous.y) ? previous.y : 55);
      }
      paintPanel(item);
    }
  }
  placePagePreviews();
  placeDefaultFloats();

  const annotationVisibility = new MutationObserver(entries => {
    placeAnnotationFloats();
    for (const {target} of entries) {
      if (!target.hidden) raise(panels.get(target.dataset.workspacePanel));
    }
  });
  for (const {panel} of annotationPanels) annotationVisibility.observe(panel, {attributes: true, attributeFilter: ['hidden']});

  document.addEventListener('pointerdown', event => {
    if (event.target.closest('#disk-generate-modal')) return;
    if (activeMenu && !activeMenu.menu.contains(event.target) && !activeMenu.move.contains(event.target)) closeMenu();
    if (activePopup && !activePopup.content.contains(event.target) && !activePopup.button.contains(event.target)) closePopup();
  });
  document.addEventListener('keydown', event => {
    if (event.key !== 'Escape') return;
    if (!byId('disk-generate-modal').hidden) {
      event.preventDefault();
      closeDiskGenerateConfirm();
      return;
    }
    if (activePopup) {
      event.preventDefault();
      event.stopImmediatePropagation();
      closePopup(true);
    } else if (!labelBar.hidden && (labelBar.contains(document.activeElement) || document.activeElement === annotationButton)) {
      setLabelControls(false);
      annotationButton.focus();
    } else {
      const opened = annotationToggles.find(({drawer, toggle}) => !drawer.hidden
        && (drawer.contains(document.activeElement) || document.activeElement === toggle));
      if (opened) {
        opened.setOpen(false);
        opened.toggle.focus();
      } else closeMenu(true);
    }
  });
  window.addEventListener('resize', () => {
    closeMenu();
    syncCompactPreviews();
    placePagePreviews();
    for (const item of defaultOrder) {
      if (item.panel.parentElement === floatingLayer(item) && !item.panel.hidden && (!item.permanentFloat || item.placed)) position(item, item.x, item.y);
    }
    placeDefaultFloats();
    if (activePopup) positionPopup(activePopup);
  });
  document.addEventListener('scroll', event => {
    if (event.target === document) {
      if (phoneLayout.matches) placeAnnotationFloats();
      else placeDefaultFloats();
    }
    if (activePopup && !activePopup.content.contains(event.target)) positionPopup(activePopup);
  }, {capture: true});
  const resize = new ResizeObserver(entries => {
    for (const {target} of entries) {
      const item = panels.get(target.dataset.workspacePanel);
      if (target.parentElement === floatingLayer(item) && !target.hidden && (!item.permanentFloat || item.placed)) position(item, item.x, item.y);
    }
    if (entries.some(({target}) => target.classList.contains('workspace-annotation-sidebar'))) placeAnnotationFloats();
    if (activePopup) positionPopup(activePopup);
  });
  for (const item of defaultOrder) resize.observe(item.panel);
  new ResizeObserver(() => requestAnimationFrame(placeDefaultFloats)).observe(floatAnchors);
  const overlayResize = new ResizeObserver(() => {
    const clock = timeDock.getBoundingClientRect();
    const floats = floatAnchors.getBoundingClientRect();
    const clockOverlapsFloats = timeHome.parentElement === diskHud && clock.right + 5 > floats.left;
    scene.style.setProperty('--workspace-float-clearance', clockOverlapsFloats ? `${timeDock.offsetHeight + 12}px` : '36px');
    scene.style.setProperty('--workspace-compact-time-clearance', `${timeDock.offsetHeight + 16}px`);
    scene.style.setProperty('--workspace-annotation-clearance',
      `${canvasTools.offsetTop + canvasTools.offsetHeight + 6}px`);
    placeAnnotationFloats();
  });
  for (const element of [scene, canvasTools, diskHud, timeDock]) overlayResize.observe(element);
  new ResizeObserver(() => requestAnimationFrame(() => {
    if (byId('body-info').clientHeight) drawMagnifier();
  })).observe(byId('body-info'));

  reset.addEventListener('click', () => {
    setSimpleMode(false);
    if (diskBody.dataset.touchSelection) setTouchSelection();
    smallFloats.forEach(restore => restore());
    closeMenu();
    closePopup();
    for (const item of popupWindows) {
      item.placed = false;
      item.width = item.height = undefined;
    }
    for (const item of defaultOrder) {
      item.onTop = false;
      item.panel.classList.remove('workspace-on-top');
      item.panel.style.removeProperty('--workspace-window-order');
      item.collapsed = false;
      item.width = item.height = undefined;
      item.home = item.defaultDock;
      if (item.permanentFloat) item.placed = false;
      else item.defaultDock.append(item.panel);
      for (const property of ['left', 'top', 'z-index', 'width', 'height']) item.panel.style.removeProperty(property);
      paintPanel(item);
    }
    lunarDetails.open = false;
    coordinateTools.setExpanded(false);
    resultToolsToggle.setExpanded(false);
    setAnnotationToolbarExpanded(false);
    if (rightIsHidden()) setRightHidden(false);
    layout.classList.remove('left-hidden', 'pane-a-hidden');
    for (const variable of ['--w-left', '--w-right', '--w-pane-a', '--disk-w', '--raw-h']) {
      document.documentElement.style.removeProperty(variable);
    }
    placeDefaultFloats();
    save();
    setStatus('已恢复默认工作区布局');
  });

  views.disk.availableFrame = unobstructedDiskFrame;
  window.__MOON_WORKSPACE__ = true;
})();
