// ==UserScript==
// @name         Zawa Chat Sync for YouTube
// @version      2.2.0
// @description  Rajoute le chat Twitch au VOD communautaire
// @author       R1 & SQR
// @match        https://www.youtube.com/*
// @match        https://m.youtube.com/*
// @icon         https://www.google.com/s2/favicons?sz=64&domain=youtube.com
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        GM_addStyle
// @grant        GM_xmlhttpRequest
// @connect      github.com
// @connect      objects.githubusercontent.com
// @connect      release-assets.githubusercontent.com
// @license      MIT
// ==/UserScript==

(function () {
  'use strict';

  const isMobile = location.hostname === 'm.youtube.com';

  // ─────────────────────────────────────────────────────────────────────────────
  //  CSS
  // ─────────────────────────────────────────────────────────────────────────────

  GM_addStyle([
    '#tw-chat-panel{--tw-bg:#0e0e10;--tw-border:#2d2d30;--tw-text:#dedee3;--tw-msg-hover:rgba(255,255,255,.04);position:relative;font-family:"Inter",-apple-system,"Segoe UI",sans-serif;font-size:13px;color:var(--tw-text);background:var(--tw-bg);border:1px solid var(--tw-border);border-radius:8px;margin-bottom:12px;overflow:hidden;display:flex;flex-direction:column;min-height:280px;width:100%;box-sizing:border-box;user-select:none}',
    '#tw-chat-panel.tw-mobile{width:calc(100% - 16px);margin:8px auto}',
    '#tw-chat-panel.tw-hidden,#tw-chat-panel .tw-hidden{display:none!important}',
    '#tw-chat-panel.tw-collapsed{min-height:0!important;height:auto!important}',
    '#tw-chat-panel .tw-header-stack{display:flex;flex-direction:column;flex-shrink:0}',
    '#tw-chat-panel.tw-collapsed .tw-toolbar{border-bottom:none}',
    '#tw-chat-panel.tw-collapsed .tw-subbar,#tw-chat-panel.tw-collapsed .tw-fallback-note,#tw-chat-panel.tw-collapsed .tw-messages,#tw-chat-panel.tw-collapsed .tw-scroll-pill{display:none!important}',
    '#tw-chat-panel .tw-toolbar{display:flex;align-items:center;justify-content:space-between;padding:7px 10px;background:#18181b;border-bottom:1px solid var(--tw-border);flex-shrink:0;gap:6px;cursor:pointer}',
    '#tw-chat-panel.tw-mobile .tw-toolbar{padding:8px 10px}',
    '#tw-chat-panel .tw-drag-grip{display:none;align-items:center;color:#9b9ba6;flex-shrink:0;margin-right:2px}',
    '#tw-chat-panel .tw-toolbar-title{font-size:13px;font-weight:600;color:#efeff1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0;flex:1}',
    '#tw-chat-panel .tw-toolbar-actions{display:flex;align-items:center;gap:4px;flex-shrink:0;cursor:default}',
    '#tw-chat-panel .tw-toolbar-btn{background:#2f2f35;color:#efeff1;border:none;border-radius:4px;padding:4px 8px;cursor:pointer;font-size:11px;display:inline-flex;align-items:center;gap:4px;transition:background .15s;line-height:1}',
    '#tw-chat-panel.tw-mobile .tw-toolbar-btn,#tw-chat-panel.tw-mobile .tw-subbar-btn{padding:6px 10px;font-size:12px}',
    '#tw-chat-panel .tw-toolbar-btn:hover{background:#46464e}',
    '#tw-chat-panel .tw-toolbar-btn.active{background:#9147ff;color:#fff}',
    '#tw-chat-panel .tw-subbar{display:flex;align-items:center;gap:6px;padding:6px 10px;background:#141417;border-bottom:1px solid var(--tw-border);flex-shrink:0;font-size:11px}',
    '#tw-chat-panel .tw-subbar input{flex:1;min-width:0;background:#0e0e10;border:1px solid #3a3a3d;border-radius:4px;padding:4px 8px;color:#efeff1;font-size:12px;outline:none}',
    '#tw-chat-panel.tw-mobile .tw-subbar input{font-size:16px}',
    '#tw-chat-panel .tw-subbar input:focus{border-color:#9147ff}',
    '#tw-chat-panel .tw-subbar-btn{background:#2f2f35;color:#efeff1;border:none;border-radius:4px;padding:4px 8px;cursor:pointer;font-size:11px;white-space:nowrap;transition:background .15s}',
    '#tw-chat-panel .tw-subbar-btn:hover{background:#46464e}',
    '#tw-chat-panel #tw-offset-input{flex:0 0 76px;text-align:center;font-variant-numeric:tabular-nums}',
    '#tw-chat-panel #tw-search-count{font-size:11px;color:#888;white-space:nowrap}',
    '#tw-chat-panel .tw-fallback-note{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:5px 10px;background:#1a1a1f;border-bottom:1px solid var(--tw-border);color:#a0a0ab;font-size:11px;line-height:1.35;flex-shrink:0}',
    '#tw-chat-panel .tw-fallback-text{min-width:0;flex:1}',
    '#tw-chat-panel .tw-fallback-close{background:none;border:none;color:#888;cursor:pointer;font-size:13px;line-height:1;padding:2px 4px;border-radius:3px;flex-shrink:0}',
    '#tw-chat-panel .tw-fallback-close:hover{color:#efeff1;background:rgba(255,255,255,.08)}',
    '#tw-chat-panel .tw-messages{flex:1;overflow-y:auto;padding:6px 0;user-select:text;scrollbar-width:none;-ms-overflow-style:none;overflow-anchor:none}',
    '#tw-chat-panel .tw-messages::-webkit-scrollbar{display:none}',
    '#tw-chat-panel .tw-msg{padding:3px 10px;font-size:13px;line-height:1.5;word-wrap:break-word;overflow-wrap:break-word;cursor:pointer;transition:background .1s}',
    '#tw-chat-panel .tw-msg.tw-anim{animation:twMsgIn .15s ease-out}',
    '#tw-chat-panel .tw-msg:hover{background:var(--tw-msg-hover)}',
    '#tw-chat-panel .tw-reply{display:flex;align-items:center;gap:4px;font-size:11px;line-height:1.25;color:#adadb8;background:rgba(255,255,255,.04);border-left:2px solid #53535f;border-radius:3px;padding:2px 6px;margin:2px 0 0;max-width:100%;overflow:hidden;transition:background .1s,border-color .1s}',
    '#tw-chat-panel .tw-reply.tw-reply-link{cursor:pointer}',
    '#tw-chat-panel .tw-reply.tw-reply-link:hover{background:rgba(145,71,255,.16);border-left-color:#9147ff;color:#efeff1}',
    '#tw-chat-panel .tw-reply svg{flex-shrink:0;opacity:.75}',
    '#tw-chat-panel .tw-reply-name{font-weight:600;color:#dedee3;flex-shrink:0}',
    '#tw-chat-panel .tw-reply-text{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0;color:#9b9ba6}',
    '#tw-chat-panel .tw-reply-tip{position:absolute;left:10px;right:10px;z-index:20;background:#1f1f23;border:1px solid #3a3a42;border-radius:6px;padding:6px 8px;font-size:12px;line-height:1.4;color:#efeff1;box-shadow:0 4px 12px rgba(0,0,0,.55);pointer-events:none;white-space:normal;word-wrap:break-word}',
    '#tw-chat-panel .tw-reply-tip-meta{font-size:11px;color:#adadb8;margin-bottom:2px}',
    '#tw-chat-panel .tw-reply-tip-time{color:#a970ff;font-weight:600;margin-right:5px}',
    '#tw-chat-panel .tw-reply-tip-name{color:#efeff1;font-weight:600}',
    '@keyframes twMsgIn{from{opacity:0}to{opacity:1}}',
    '#tw-chat-panel .tw-msg-time{display:inline-block;font-size:10px;color:#9147ff;font-weight:600;margin-right:6px;font-variant-numeric:tabular-nums;vertical-align:middle}',
    '#tw-chat-panel .tw-badge{display:inline-block;font-size:10px;font-weight:600;padding:0 4px;border-radius:3px;margin-right:2px;vertical-align:middle;line-height:1.6}',
    '#tw-chat-panel .tw-badge-default{background:#555;color:#ccc}',
    '#tw-chat-panel .tw-badge-img{vertical-align:middle;height:18px;width:auto;margin-right:2px}',
    '#tw-chat-panel .tw-name{font-weight:600;margin-right:5px;vertical-align:middle}',
    '#tw-chat-panel .tw-body{vertical-align:middle}',
    '#tw-chat-panel .tw-body .tw-mention{color:#4fc3f7;font-weight:500}',
    '#tw-chat-panel .tw-body .tw-emote{vertical-align:middle;height:28px;width:auto;margin:-2px 0}',
    '#tw-chat-panel .tw-empty{padding:40px 20px;text-align:center;color:#777;font-size:13px}',
    '#tw-chat-panel .tw-more-btn{display:block;width:calc(100% - 20px);margin:8px 10px;padding:6px;background:#26262c;color:#efeff1;border:1px solid #3a3a3d;border-radius:4px;cursor:pointer;font-size:12px;text-align:center}',
    '#tw-chat-panel .tw-more-btn:hover{background:#3a3a3d}',
    '#tw-chat-panel .tw-scroll-pill{position:absolute;bottom:10px;left:50%;transform:translateX(-50%);z-index:16;display:inline-flex;align-items:center;gap:6px;padding:6px 12px;max-width:calc(100% - 20px);background:rgba(24,24,27,.94);color:#efeff1;border:1px solid rgba(145,71,255,.75);border-radius:999px;font-size:12px;font-weight:600;line-height:1.2;cursor:pointer;white-space:nowrap;box-shadow:0 4px 14px rgba(0,0,0,.6);backdrop-filter:blur(8px);-webkit-backdrop-filter:blur(8px);transition:background .15s,border-color .15s,transform .15s;animation:twPillIn .15s ease-out}',
    '#tw-chat-panel .tw-scroll-pill:hover{background:#9147ff;border-color:#a970ff;color:#fff}',
    '#tw-chat-panel .tw-scroll-pill svg{flex-shrink:0}',
    '#tw-chat-panel .tw-scroll-pill-text{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
    '@keyframes twPillIn{from{opacity:0;transform:translate(-50%,6px)}to{opacity:1;transform:translate(-50%,0)}}',
    '#tw-chat-panel .tw-overlay-only{display:none!important}',
    '#tw-chat-panel .tw-resize-handle,#tw-chat-panel .tw-resize-corner,#tw-chat-panel .tw-unlock-pill{display:none}',
    '#tw-chat-panel.tw-overlay{--tw-msg-hover:rgba(255,255,255,.1);position:fixed!important;z-index:2147483640!important;margin:0!important;min-width:220px;min-height:140px;background:rgba(14,14,16,var(--tw-overlay-bg-alpha,0));border:1px solid transparent;border-radius:10px;box-shadow:none;transition:border-color .18s ease,box-shadow .18s ease}',
    '#tw-chat-panel.tw-overlay .tw-overlay-only{display:inline-flex!important}',
    '#tw-chat-panel.tw-overlay .tw-docked-only{display:none!important}',
    '#tw-chat-panel.tw-overlay .tw-drag-grip{display:inline-flex}',
    '#tw-chat-panel.tw-overlay:not(.tw-overlay-locked):hover,#tw-chat-panel.tw-overlay.tw-interacting,#tw-chat-panel.tw-overlay.tw-subbar-open,#tw-chat-panel.tw-overlay.tw-just-opened{border-color:rgba(255,255,255,.24);box-shadow:0 8px 28px rgba(0,0,0,.45)}',
    '#tw-chat-panel.tw-overlay .tw-header-stack{position:absolute;top:0;left:0;right:0;z-index:15;opacity:0;pointer-events:none;transition:opacity .18s ease;background:rgba(20,20,24,.88);backdrop-filter:blur(8px);-webkit-backdrop-filter:blur(8px);border-bottom:1px solid rgba(255,255,255,.12);border-radius:9px 9px 0 0}',
    '#tw-chat-panel.tw-overlay:not(.tw-overlay-locked):hover .tw-header-stack,#tw-chat-panel.tw-overlay.tw-interacting .tw-header-stack,#tw-chat-panel.tw-overlay.tw-subbar-open .tw-header-stack,#tw-chat-panel.tw-overlay.tw-just-opened .tw-header-stack{opacity:1;pointer-events:auto}',
    '#tw-chat-panel.tw-overlay .tw-toolbar{background:transparent;border-bottom:none;padding:6px 8px;cursor:grab}',
    '#tw-chat-panel.tw-overlay.tw-dragging .tw-toolbar{cursor:grabbing}',
    '#tw-chat-panel.tw-overlay .tw-toolbar-btn{padding:4px 6px;background:rgba(255,255,255,.12)}',
    '#tw-chat-panel.tw-overlay .tw-toolbar-btn:hover{background:rgba(255,255,255,.22)}',
    '#tw-chat-panel.tw-overlay .tw-toolbar-btn.active{background:#9147ff}',
    '#tw-chat-panel.tw-overlay .tw-toolbar-btn .tw-btn-lbl{display:none}',
    '#tw-chat-panel.tw-overlay .tw-subbar{background:rgba(16,16,20,.92);border-top:1px solid rgba(255,255,255,.08);border-bottom:none;padding:6px 8px}',
    '#tw-chat-panel.tw-overlay .tw-fallback-note{background:rgba(24,24,30,.92);border-top:1px solid rgba(255,255,255,.08);border-bottom:none}',
    '#tw-chat-panel .tw-overlay-controls{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;padding:7px 8px}',
    '#tw-chat-panel .tw-ov-field{display:inline-flex;align-items:center;gap:5px;color:#d6d6de;font-size:11px;white-space:nowrap}',
    '#tw-chat-panel .tw-ov-field input[type="range"]{width:64px;height:4px;accent-color:#9147ff;cursor:pointer;margin:0;padding:0;background:transparent;border:none;flex:none}',
    '#tw-chat-panel .tw-ov-val{min-width:28px;color:#adadb8;font-variant-numeric:tabular-nums;font-size:10px;text-align:right}',
    '#tw-chat-panel .tw-ov-check{display:inline-flex;align-items:center;gap:4px;color:#d6d6de;font-size:11px;cursor:pointer;white-space:nowrap}',
    '#tw-chat-panel .tw-ov-check input[type="checkbox"]{accent-color:#9147ff;cursor:pointer;margin:0;flex:none}',
    '#tw-chat-panel.tw-overlay .tw-messages{padding:34px 4px 8px;opacity:var(--tw-overlay-opacity,1)}',
    '#tw-chat-panel.tw-overlay:not(:hover):not(.tw-subbar-open):not(.tw-searching):not(.tw-interacting) .tw-messages{-webkit-mask-image:linear-gradient(to bottom,transparent 0%,rgba(0,0,0,.7) 10%,#000 22%,#000 100%);mask-image:linear-gradient(to bottom,transparent 0%,rgba(0,0,0,.7) 10%,#000 22%,#000 100%)}',
    '#tw-chat-panel.tw-overlay .tw-msg{padding:2px 8px;font-size:var(--tw-overlay-font-size,13px);line-height:1.42;color:#ffffff;font-weight:500;border-radius:4px}',
    '#tw-chat-panel.tw-overlay .tw-msg.tw-anim{animation:twMsgInOverlay .18s ease-out}',
    '@keyframes twMsgInOverlay{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:translateY(0)}}',
    '#tw-chat-panel.tw-overlay .tw-name{font-weight:700}',
    '#tw-chat-panel.tw-overlay .tw-body .tw-mention{color:#64d2ff}',
    '#tw-chat-panel.tw-overlay .tw-body .tw-emote{height:calc(var(--tw-overlay-font-size,13px) * 2.1);width:auto}',
    '#tw-chat-panel.tw-overlay .tw-badge-img{height:calc(var(--tw-overlay-font-size,13px) * 1.35);width:auto}',
    '#tw-chat-panel.tw-overlay .tw-reply{background:rgba(0,0,0,.42);border-left-color:#a970ff;color:#e6e6ec}',
    '#tw-chat-panel.tw-overlay .tw-reply-text{color:#cfcfd8}',
    '#tw-chat-panel.tw-overlay .tw-empty{color:rgba(255,255,255,.78)}',
    '#tw-chat-panel.tw-overlay.tw-overlay-shadow .tw-msg,#tw-chat-panel.tw-overlay.tw-overlay-shadow .tw-empty{text-shadow:-1px -1px 0 rgba(0,0,0,.88),1px -1px 0 rgba(0,0,0,.88),-1px 1px 0 rgba(0,0,0,.88),1px 1px 0 rgba(0,0,0,.88),0 1px 3px rgba(0,0,0,.95),0 0 7px rgba(0,0,0,.78)}',
    '#tw-chat-panel.tw-overlay.tw-overlay-shadow .tw-body .tw-emote,#tw-chat-panel.tw-overlay.tw-overlay-shadow .tw-badge-img{filter:drop-shadow(0 1px 2px rgba(0,0,0,.95)) drop-shadow(0 0 1px rgba(0,0,0,.9))}',
    '#tw-chat-panel.tw-overlay:not(.tw-overlay-locked) .tw-resize-handle{display:block;position:absolute;z-index:20;touch-action:none}',
    '#tw-chat-panel.tw-overlay .tw-resize-n{top:0;left:10px;right:10px;height:6px;cursor:ns-resize}',
    '#tw-chat-panel.tw-overlay .tw-resize-s{bottom:0;left:10px;right:10px;height:6px;cursor:ns-resize}',
    '#tw-chat-panel.tw-overlay .tw-resize-e{top:10px;bottom:10px;right:0;width:6px;cursor:ew-resize}',
    '#tw-chat-panel.tw-overlay .tw-resize-w{top:10px;bottom:10px;left:0;width:6px;cursor:ew-resize}',
    '#tw-chat-panel.tw-overlay .tw-resize-ne{top:0;right:0;width:12px;height:12px;cursor:nesw-resize}',
    '#tw-chat-panel.tw-overlay .tw-resize-nw{top:0;left:0;width:12px;height:12px;cursor:nwse-resize}',
    '#tw-chat-panel.tw-overlay .tw-resize-se{bottom:0;right:0;width:14px;height:14px;cursor:nwse-resize}',
    '#tw-chat-panel.tw-overlay .tw-resize-sw{bottom:0;left:0;width:12px;height:12px;cursor:nesw-resize}',
    '#tw-chat-panel.tw-overlay:not(.tw-overlay-locked) .tw-resize-corner{display:flex;position:absolute;right:3px;bottom:3px;width:12px;height:12px;color:rgba(255,255,255,.7);pointer-events:none;opacity:0;transition:opacity .18s ease;z-index:19}',
    '#tw-chat-panel.tw-overlay:not(.tw-overlay-locked):hover .tw-resize-corner,#tw-chat-panel.tw-overlay.tw-interacting .tw-resize-corner,#tw-chat-panel.tw-overlay.tw-just-opened .tw-resize-corner{opacity:.85}',
    '#tw-chat-panel.tw-overlay.tw-overlay-locked{pointer-events:none!important;border-color:transparent!important;box-shadow:none!important}',
    '#tw-chat-panel.tw-overlay.tw-overlay-locked .tw-header-stack,#tw-chat-panel.tw-overlay.tw-overlay-locked .tw-resize-handle,#tw-chat-panel.tw-overlay.tw-overlay-locked .tw-resize-corner{display:none!important}',
    '#tw-chat-panel.tw-overlay.tw-overlay-locked .tw-unlock-pill{display:inline-flex;align-items:center;gap:4px;position:absolute;top:6px;right:6px;z-index:25;pointer-events:auto;background:rgba(20,20,24,.78);color:#efeff1;border:1px solid rgba(255,255,255,.18);border-radius:999px;padding:4px 8px;font-size:11px;cursor:pointer;opacity:.14;transition:opacity .18s ease,background .15s ease;backdrop-filter:blur(6px);-webkit-backdrop-filter:blur(6px)}',
    '#tw-chat-panel.tw-overlay.tw-overlay-locked .tw-unlock-pill:hover{opacity:.96;background:#9147ff;border-color:#a970ff;color:#fff}',
    '.ytp-button.tw-ytp-overlay-btn{display:inline-flex!important;align-items:center;justify-content:center;vertical-align:top;position:relative;opacity:.92;transition:opacity .15s}',
    '.ytp-button.tw-ytp-overlay-btn:hover{opacity:1}',
    '.ytp-button.tw-ytp-overlay-btn.tw-active{color:#b983ff}',
    '.ytp-button.tw-ytp-overlay-btn.tw-active::after{content:"";position:absolute;bottom:7px;left:50%;transform:translateX(-50%);width:14px;height:2px;border-radius:2px;background:#a970ff}'
  ].join(''));

  // State
  let chatData = null;
  let allMessages = [];
  let shownIndex = 0;
  let offsetMs = GM_getValue('offsetMs', 0);

  const badgeCache = {};
  let lastVideoTime = -1;
  let panelHeight = 300;
  let statusMessage = 'En attente du chat...';

  let panelEl = null;
  let currentVideoId = null;
  let lastHref = '';
  let panelAllowed = false;
  let fetchedForVideoId = null;
  let detectTimer = null;
  const navDetailsCache = {};
  const mobileFetchStarted = new Set();

  let isCollapsed = false;
  let isSearchOpen = false;
  let isSyncOpen = false;
  let isOverlaySettingsOpen = false;
  let searchQuery = '';
  let searchMatches = [];
  let searchRenderedCount = 0;
  let searchTimer = null;

  // Auto-scroll / Twitch-style pause state
  let isAutoScrollPaused = false;
  let unreadCount = 0;
  let lastKnownScrollTop = 0;
  let isProgrammaticScroll = false;
  let programmaticScrollTimer = null;

  // Overlay / Floating Chat state (desktop)
  let isOverlay = false;
  let overlayManual = GM_getValue('overlayManual', false);
  let overlayAutoTheater = GM_getValue('overlayAutoTheater', true);
  let overlayBgAlpha = GM_getValue('overlayBgAlpha', 0);
  let overlayOpacity = GM_getValue('overlayOpacity', 100);
  let overlayFontSize = GM_getValue('overlayFontSize', 13);
  let overlayShadow = GM_getValue('overlayShadow', true);
  let overlayLocked = GM_getValue('overlayLocked', false);
  let overlayRect = GM_getValue('overlayRect', null);
  let overlayDismissedInTheater = false;
  let lastTheaterState = false;
  let playerOverlayBtn = null;
  let justOpenedTimer = null;

  const CLIENT_ID = 'kimne78kx3ncx6brgo4mv6wki5h1ko';
  const GQL_URL = 'https://gql.twitch.tv/gql';

  // SVG Helpers
  function createSvg(pathD, size = 13) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('width', String(size));
    svg.setAttribute('height', String(size));
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('fill', 'currentColor');
    const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    path.setAttribute('d', pathD);
    svg.appendChild(path);
    return svg;
  }

  // Badge CDN
  function badgeKey(setId, version) {
    return (setId || '') + '_' + (version || '');
  }

  function badgeUrl(setId, version) {
    return badgeCache[badgeKey(setId, version)] || badgeCache[badgeKey(setId, '')] || badgeCache[badgeKey(setId, '1')] || null;
  }

  function badgeLabel(badge) {
    const id = (badge._id || '').toLowerCase();
    if (id === 'moderator' || id === 'mod') return 'mod';
    if (id === 'vip') return 'vip';
    if (id === 'subscriber' || id === 'sub') return 'sub' + (badge.version ? '/' + badge.version : '');
    if (id === 'partner') return 'partner';
    if (id === 'bits') return badge.version ? 'bits/' + badge.version : 'bits';
    if (id === 'sub-gifter' || id === 'subgifter') return 'gifter';
    if (id === 'no_video' || id === 'novideo') return 'no video';
    return id.slice(0, 8);
  }

  function refreshBadgesInDom() {
    const container = panelEl?.querySelector('.tw-messages');
    if (!container) return;
    for (const span of container.querySelectorAll('.tw-badge-default')) {
      const url = badgeUrl(span.dataset.bid, span.dataset.bver);
      if (!url) continue;
      const img = document.createElement('img');
      img.className = 'tw-badge-img';
      img.src = url;
      img.alt = span.textContent;
      img.title = span.textContent;
      span.replaceWith(img);
    }
  }

  async function fetchBadges(channel) {
    if (!channel) return;
    const login = channel.toLowerCase();
    const headers = { 'Client-ID': CLIENT_ID, 'Content-Type': 'text/plain;charset=UTF-8' };

    const gqlBadgeReq = (operationName, sha256Hash, variables) =>
      fetch(GQL_URL, {
        method: 'POST',
        headers,
        body: JSON.stringify({
          operationName,
          variables,
          extensions: { persistedQuery: { version: 1, sha256Hash } }
        })
      }).then(r => r.json());

    const [globalRes, channelRes] = await Promise.allSettled([
      gqlBadgeReq('GlobalBadges', '9db27e18d61ee393ccfdec8c7d90f14f9a11266298c2e5eb808550b77d7bcdf6'),
      gqlBadgeReq('ChatList_Badges', '838a7e0b47c09cac05f93ff081a9ff4f876b68f7624f0fc465fe30031e372fc2', { channelLogin: login })
    ]);

    let updated = false;
    if (globalRes.status === 'fulfilled') {
      for (const b of (globalRes.value.data?.badges || [])) {
        if (b.setID && b.image1x) {
          badgeCache[badgeKey(b.setID, b.version)] = b.image1x;
          updated = true;
        }
      }
    } else {
      console.warn('[TwChat] GlobalBadges fetch failed:', globalRes.reason);
    }

    if (channelRes.status === 'fulfilled') {
      for (const b of (channelRes.value.data?.user?.broadcastBadges || [])) {
        if (b.setID && b.image1x) {
          badgeCache[badgeKey(b.setID, b.version)] = b.image1x;
          updated = true;
        }
      }
    } else {
      console.warn('[TwChat] ChatList_Badges fetch failed:', channelRes.reason);
    }

    if (updated) refreshBadgesInDom();
  }

  // Formatting & Rendering
  function nameColor(name) {
    if (!name) return '#888';
    let h = 0;
    for (let i = 0; i < name.length; i++)
      h = name.charCodeAt(i) + ((h << 5) - h);
    return 'hsl(' + (Math.abs(h) % 360) + ', 60%, 55%)';
  }

  function formatTime(sec) {
    if (sec == null || sec < 0) return '0:00';
    const total = Math.floor(sec);
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    return h > 0
      ? h + ':' + String(m).padStart(2, '0') + ':' + String(s).padStart(2, '0')
      : m + ':' + String(s).padStart(2, '0');
  }

  function parseTime(ts) {
    if (!ts) return 0;
    let d = new Date(ts);
    if (isNaN(d)) d = new Date(Number(ts));
    return d.getTime();
  }

  function appendText(frag, text) {
    for (const part of text.split(/(@\w+)/g)) {
      if (!part) continue;
      if (part.startsWith('@')) {
        const span = document.createElement('span');
        span.className = 'tw-mention';
        span.textContent = part;
        frag.appendChild(span);
      } else {
        frag.appendChild(document.createTextNode(part));
      }
    }
  }

  function renderBody(body, emotes, startOffset = 0) {
    const frag = document.createDocumentFragment();
    if (!body) return frag;
    const sorted = (emotes || []).slice().sort((a, b) => a.start - b.start);
    let pos = startOffset;
    for (const e of sorted) {
      if (e.end <= pos) continue;
      const start = Math.max(e.start, pos);
      if (start > pos) appendText(frag, body.slice(pos, start));
      const img = document.createElement('img');
      img.className = 'tw-emote';
      img.src = 'https://static-cdn.jtvnw.net/emoticons/v2/' + e.emoticon_id + '/default/dark/1.0';
      img.alt = body.slice(start, e.end);
      img.loading = 'lazy';
      frag.appendChild(img);
      pos = e.end;
    }
    if (pos < body.length) appendText(frag, body.slice(pos));
    return frag;
  }

  function showReplyTip(replyDiv, msg) {
    const tip = panelEl?.querySelector('.tw-reply-tip');
    if (!tip) return;
    tip.textContent = '';

    const meta = document.createElement('div');
    meta.className = 'tw-reply-tip-meta';
    if (msg._replyTime != null) {
      const tSpan = document.createElement('span');
      tSpan.className = 'tw-reply-tip-time';
      tSpan.textContent = formatTime(Math.max(0, msg._replyTime + offsetMs / 1000));
      meta.appendChild(tSpan);
    }
    const nSpan = document.createElement('span');
    nSpan.className = 'tw-reply-tip-name';
    nSpan.textContent = '@' + msg._replyName;
    meta.appendChild(nSpan);
    tip.appendChild(meta);

    if (msg._replyBody) {
      const bodyDiv = document.createElement('div');
      bodyDiv.textContent = msg._replyBody;
      tip.appendChild(bodyDiv);
    }

    tip.classList.remove('tw-hidden');

    const panelRect = panelEl.getBoundingClientRect();
    const replyRect = replyDiv.getBoundingClientRect();
    let top = replyRect.top - panelRect.top - tip.offsetHeight - 4;
    if (top < 36) top = replyRect.bottom - panelRect.top + 4;
    tip.style.top = Math.max(4, top) + 'px';
  }

  function hideReplyTip() {
    panelEl?.querySelector('.tw-reply-tip')?.classList.add('tw-hidden');
  }

  function createMessageEl(msg, idx, options = {}) {
    const div = document.createElement('div');
    div.className = options.animate ? 'tw-msg tw-anim' : 'tw-msg';
    div.dataset.midx = idx;

    if (msg._replyName) {
      const replyDiv = document.createElement('div');
      replyDiv.className = 'tw-reply';
      replyDiv.appendChild(createSvg('M10 9V5l-7 7 7 7v-4.1c5 0 8.5 1.6 11 5.1-1-5-4-10-11-11z', 11));

      const rName = document.createElement('span');
      rName.className = 'tw-reply-name';
      rName.textContent = '@' + msg._replyName;
      replyDiv.appendChild(rName);

      let rText = null;
      if (msg._replyBody) {
        rText = document.createElement('span');
        rText.className = 'tw-reply-text';
        rText.textContent = ': ' + msg._replyBody;
        replyDiv.appendChild(rText);
      }

      if (msg._replyTime != null) {
        replyDiv.classList.add('tw-reply-link');
        const replyTargetSec = Math.max(0, msg._replyTime + offsetMs / 1000);
        replyDiv.title = formatTime(replyTargetSec) + ' – cliquer pour aller au message d\'origine';
        replyDiv.addEventListener('click', (e) => {
          e.stopPropagation();
          hideReplyTip();
          const video = document.querySelector('video');
          if (video) {
            video.currentTime = replyTargetSec;
            video.play();
          }
        });
      } else {
        replyDiv.title = '@' + msg._replyName + (msg._replyBody ? ': ' + msg._replyBody : '');
      }

      if (rText) {
        replyDiv.addEventListener('mouseenter', () => {
          if (rText.scrollWidth > rText.clientWidth + 1) {
            showReplyTip(replyDiv, msg);
          }
        });
        replyDiv.addEventListener('mouseleave', hideReplyTip);
      }

      div.appendChild(replyDiv);
    }

    if (options.showTime && msg._t != null) {
      const timeSpan = document.createElement('span');
      timeSpan.className = 'tw-msg-time';
      timeSpan.textContent = formatTime(Math.max(0, msg._t + offsetMs / 1000));
      div.appendChild(timeSpan);
    }

    if (msg.badges) {
      for (const b of msg.badges) {
        const url = badgeUrl(b._id, b.version);
        if (url) {
          const img = document.createElement('img');
          img.className = 'tw-badge-img';
          img.src = url;
          img.alt = badgeLabel(b);
          img.title = badgeLabel(b);
          div.appendChild(img);
        } else {
          const span = document.createElement('span');
          span.className = 'tw-badge tw-badge-default';
          span.dataset.bid = b._id || '';
          span.dataset.bver = b.version || '';
          span.textContent = badgeLabel(b);
          div.appendChild(span);
        }
      }
    }

    const name = msg._displayName || '?';
    const nameSpan = document.createElement('span');
    nameSpan.className = 'tw-name';
    nameSpan.style.color = msg.commenter?.color || nameColor(name);
    nameSpan.textContent = name;
    div.appendChild(nameSpan);

    const bodySpan = document.createElement('span');
    bodySpan.className = 'tw-body';
    bodySpan.appendChild(renderBody(msg._body, msg.message?.emotes, msg._bodyOffset));
    div.appendChild(bodySpan);

    if (msg._t != null) {
      const targetSec = Math.max(0, msg._t + offsetMs / 1000);
      div.title = formatTime(targetSec) + ' – cliquer pour aller a ce moment';
      div.addEventListener('click', () => {
        if (window.getSelection?.().toString().trim()) return;
        const video = document.querySelector('video');
        if (video) {
          video.currentTime = targetSec;
          video.play();
        }
      });
    }

    return div;
  }

  // Load & Clear Chat
  function loadChat(data) {
    const isVod = Array.isArray(data?.comments);
    const rawList = isVod ? data.comments : (Array.isArray(data?.messages) ? data.messages : null);
    if (!rawList) {
      console.warn('[TwChat] Format JSON inconnu');
      showEmptyState('Format JSON non reconnu.');
      return;
    }

    chatData = data;
    shownIndex = 0;
    lastVideoTime = -1;

    const startMs = (!isVod && rawList.length > 0 && rawList[0].timestamp) ? (parseTime(rawList[0].timestamp) || 0) : 0;
    const byId = new Map();
    allMessages = [];

    for (let i = 0; i < rawList.length; i++) {
      const item = rawList[i];
      const name = item.commenter ? (item.commenter.display_name || item.commenter.displayName || '?') : '?';
      const body = item.message ? (item.message.body || '') : '';
      let t = null;
      if (isVod) {
        if (item.content_offset_seconds != null) t = Number(item.content_offset_seconds);
      } else {
        const ms = parseTime(item.timestamp);
        if (ms) t = (ms - startMs) / 1000;
      }

      const r = item.reply || item.parent || item.parentComment || item.parent_comment || item.replyTo || item.reply_to;
      const unp = item.tags || item.user_notice_params || item.message?.user_notice_params || {};
      const parentId = r?.id || r?._id || r?.msg_id || r?.parent_msg_id || r?.parentMsgId || unp['reply-parent-msg-id'] || item.reply_parent_msg_id || item.parent_id || item.parentId;
      let replyName = r?.display_name || r?.displayName || r?.parent_display_name || r?.parentDisplayName || r?.user_name || r?.parent_user_name || r?.commenter?.display_name || r?.commenter?.displayName || r?.author?.display_name || r?.author?.name || unp['reply-parent-display-name'] || unp['reply-parent-user-login'] || item.reply_parent_display_name || '';
      let replyBody = r?.body || r?.msg_body || r?.parent_msg_body || r?.parentMsgBody || r?.text || r?.message?.body || unp['reply-parent-msg-body'] || item.reply_parent_msg_body || '';
      let replyTime = null;

      if (parentId && byId.has(parentId)) {
        const parentMsg = byId.get(parentId);
        if (!replyName) replyName = parentMsg._displayName;
        if (!replyBody) replyBody = parentMsg._body;
        replyTime = parentMsg._t;
      }

      if (!replyName && body.startsWith('@')) {
        const m = body.match(/^@([A-Za-z0-9_]+)\s+\S/);
        if (m) {
          const target = m[1].toLowerCase();
          const minIdx = Math.max(0, allMessages.length - 80);
          for (let j = allMessages.length - 1; j >= minIdx; j--) {
            const prev = allMessages[j];
            if (t != null && prev._t != null && (t - prev._t) > 180) break;
            const prevLogin = prev.commenter?.name ? prev.commenter.name.toLowerCase() : '';
            if (prev._displayName.toLowerCase() === target || prevLogin === target) {
              replyName = prev._displayName;
              replyBody = prev._body;
              replyTime = prev._t;
              break;
            }
          }
        }
      } else if (replyName && replyTime == null) {
        const target = replyName.toLowerCase();
        const minIdx = Math.max(0, allMessages.length - 200);
        for (let j = allMessages.length - 1; j >= minIdx; j--) {
          const prev = allMessages[j];
          if (t != null && prev._t != null && (t - prev._t) > 600) break;
          if (prev._displayName.toLowerCase() === target && (!replyBody || prev._body === replyBody)) {
            replyTime = prev._t;
            break;
          }
        }
      }

      let bodyOffset = 0;
      if (replyName) {
        const prefixMatch = body.match(/^@([A-Za-z0-9_]+)\s+/);
        if (prefixMatch && body.length > prefixMatch[0].length) {
          const mentioned = prefixMatch[1].toLowerCase();
          const replyLogin = (r?.user_name || r?.parent_user_name || r?.commenter?.name || unp['reply-parent-user-login'] || '').toLowerCase();
          if (mentioned === replyName.toLowerCase() || (replyLogin && mentioned === replyLogin)) {
            bodyOffset = prefixMatch[0].length;
          }
        }
      }

      const msgObj = {
        id: item._id,
        commenter: item.commenter,
        message: item.message,
        badges: item.badges || [],
        _t: t,
        _displayName: name,
        _body: body,
        _bodyOffset: bodyOffset,
        _replyName: replyName,
        _replyBody: replyBody,
        _replyTime: replyTime,
        _searchLower: (name + ' ' + body).toLowerCase()
      };
      if (item._id) byId.set(item._id, msgObj);
      allMessages.push(msgObj);
    }

    for (let i = 1; i < allMessages.length; i++) {
      if ((allMessages[i]._t ?? -1) < (allMessages[i - 1]._t ?? -1)) {
        allMessages.sort((a, b) => (a._t ?? 0) - (b._t ?? 0));
        break;
      }
    }

    const detectedChannel = data.channel || data.channel_name || (currentVideoId ? detectStreamerFromDesc(currentVideoId) : '') || '';
    if (detectedChannel && !data._isSubtitleFallback) fetchBadges(detectedChannel);
    panelEl?.querySelector('.tw-fallback-note')?.classList.toggle('tw-hidden', !data._isSubtitleFallback);
    updateToolbarHeader(detectedChannel || 'Twitch Chat', allMessages.length);

    if (searchQuery) {
      performSearch(searchQuery);
    } else {
      const video = document.querySelector('video');
      syncToTime(video ? video.currentTime : 0, true);
    }
  }

  function resetSearchState() {
    searchQuery = '';
    searchMatches = [];
    searchRenderedCount = 0;
    if (panelEl) {
      panelEl.classList.remove('tw-searching');
      const searchInput = panelEl.querySelector('#tw-search-input');
      const searchCount = panelEl.querySelector('#tw-search-count');
      if (searchInput) searchInput.value = '';
      if (searchCount) searchCount.textContent = '';
    }
  }

  function clearChat(emptyMsg = 'En attente du chat...') {
    chatData = null;
    allMessages = [];
    shownIndex = 0;
    lastVideoTime = -1;
    setAutoScrollPaused(false);
    hideReplyTip();
    panelEl?.querySelector('.tw-fallback-note')?.classList.add('tw-hidden');
    resetSearchState();
    updateToolbarHeader('Twitch Chat', 0);
    showEmptyState(emptyMsg);
  }

  function updateToolbarHeader(channelName, msgCount) {
    const titleEl = panelEl?.querySelector('.tw-toolbar-title');
    if (titleEl) {
      titleEl.textContent = channelName || 'Twitch Chat';
      titleEl.title = msgCount > 0 ? `${channelName} (${msgCount.toLocaleString('fr-FR')} messages)` : (channelName || '');
    }
  }

  function showEmptyState(text) {
    statusMessage = text;
    const container = panelEl?.querySelector('.tw-messages');
    if (!container) return;
    container.textContent = '';
    const empty = document.createElement('div');
    empty.className = 'tw-empty';
    empty.textContent = text;
    container.appendChild(empty);
  }

  // Panel Injection
  function isElementVisible(el) {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 150 && getComputedStyle(el).display !== 'none';
  }

  function findInsertionPoint(allowHidden = false) {
    if (isMobile) {
      const meta = document.querySelector('ytm-slim-video-metadata-section-renderer');
      if ((allowHidden ? Boolean(meta) : isElementVisible(meta)) && meta.parentElement) {
        return { parent: meta.parentElement, before: meta.nextSibling };
      }
      const watchNext = document.querySelector('ytm-single-column-watch-next-results-renderer');
      if (allowHidden ? Boolean(watchNext) : isElementVisible(watchNext)) {
        return { parent: watchNext, before: watchNext.firstChild };
      }
      return null;
    }

    const selectors = [
      'ytd-watch-flexy #secondary #secondary-inner',
      'ytd-watch-flexy #secondary',
      'ytd-watch-flexy #below',
      'ytd-watch-flexy #primary-inner #below'
    ];
    for (const sel of selectors) {
      const el = document.querySelector(sel);
      if (allowHidden ? Boolean(el) : isElementVisible(el)) return { parent: el, before: el.firstChild };
    }
    return null;
  }

  function setCollapsed(collapsed) {
    isCollapsed = collapsed;
    if (!panelEl) return;
    if (isCollapsed) hideReplyTip();
    panelEl.classList.toggle('tw-collapsed', isCollapsed);
    updateScrollPill();
    const toolbar = panelEl.querySelector('.tw-toolbar');
    if (toolbar) {
      toolbar.title = isCollapsed ? 'Cliquer pour ouvrir le chat' : 'Cliquer pour replier le chat';
    }
    if (!isCollapsed) {
      resizePanelToVideo();
      if (chatData && !searchQuery) {
        const video = document.querySelector('video');
        syncToTime(video ? video.currentTime : 0, true);
      }
    }
  }

  function scrollToBottom(container = panelEl?.querySelector('.tw-messages')) {
    if (!container) return;
    isProgrammaticScroll = true;
    container.scrollTop = container.scrollHeight;
    lastKnownScrollTop = container.scrollTop;
    if (programmaticScrollTimer) clearTimeout(programmaticScrollTimer);
    programmaticScrollTimer = setTimeout(() => {
      isProgrammaticScroll = false;
      programmaticScrollTimer = null;
      if (container) lastKnownScrollTop = container.scrollTop;
    }, 60);
  }

  function updateScrollPill() {
    const pill = panelEl?.querySelector('#tw-scroll-pill');
    if (!pill) return;
    const show = isAutoScrollPaused && !searchQuery && !isCollapsed && !overlayLocked;
    pill.classList.toggle('tw-hidden', !show);
    if (!show) return;
    const lbl = pill.querySelector('.tw-scroll-pill-text');
    if (lbl) {
      if (unreadCount <= 0) {
        lbl.textContent = 'Chat en pause \u00b7 Aller en bas';
      } else if (unreadCount === 1) {
        lbl.textContent = '1 nouveau message \u00b7 Aller en bas';
      } else {
        lbl.textContent = unreadCount + ' nouveaux messages \u00b7 Aller en bas';
      }
    }
  }

  function setAutoScrollPaused(paused) {
    const next = Boolean(paused);
    if (isAutoScrollPaused === next) {
      updateScrollPill();
      return;
    }
    isAutoScrollPaused = next;
    if (!isAutoScrollPaused) {
      unreadCount = 0;
    }
    updateScrollPill();
  }

  function resumeAutoScroll() {
    setAutoScrollPaused(false);
    const container = panelEl?.querySelector('.tw-messages');
    if (!container) return;
    while (container.childElementCount > 150) {
      container.removeChild(container.firstElementChild);
    }
    scrollToBottom(container);
  }

  function stopYtKeyPropagation(el) {
    for (const ev of ['keydown', 'keyup', 'keypress']) {
      el.addEventListener(ev, (e) => e.stopPropagation());
    }
  }

  function clampVal(v, min, max) {
    return Math.max(min, Math.min(max, v));
  }

  function isTheaterMode() {
    if (isMobile) return false;
    return Boolean(document.querySelector('ytd-watch-flexy[theater]'));
  }

  function getOverlayHost() {
    return document.fullscreenElement || document.body;
  }

  function getDefaultOverlayRect() {
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const player = document.querySelector('#movie_player') || document.querySelector('video');
    const pr = player ? player.getBoundingClientRect() : null;
    if (pr && pr.width > 200 && pr.height > 150) {
      const w = clampVal(Math.round(pr.width * 0.28), 260, Math.min(360, vw - 16));
      const h = clampVal(Math.round(pr.height * 0.72), 200, Math.min(520, vh - 16));
      const x = clampVal(Math.round(pr.right - w - 16), 8, Math.max(8, vw - w - 8));
      const y = clampVal(Math.round(pr.top + 16), 8, Math.max(8, vh - h - 8));
      return { x, y, w, h };
    }
    const w = Math.min(340, vw - 16);
    const h = Math.min(420, vh - 16);
    return {
      x: Math.max(8, vw - w - 20),
      y: Math.max(8, Math.round((vh - h) / 2)),
      w,
      h
    };
  }

  function applyOverlayRect(rect, save = false) {
    if (!panelEl || !isOverlay) return;
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const w = clampVal(Math.round(rect.w), 220, Math.max(220, vw - 12));
    const h = clampVal(Math.round(rect.h), 140, Math.max(140, vh - 12));
    const x = clampVal(Math.round(rect.x), 0, Math.max(0, vw - w));
    const y = clampVal(Math.round(rect.y), 0, Math.max(0, vh - h));
    panelEl.style.left = x + 'px';
    panelEl.style.top = y + 'px';
    panelEl.style.width = w + 'px';
    panelEl.style.height = h + 'px';
    if (save) {
      overlayRect = { x, y, w, h };
      GM_setValue('overlayRect', overlayRect);
    }
  }

  function clampOverlayToViewport() {
    if (!panelEl || !isOverlay) return;
    const base = overlayRect || getDefaultOverlayRect();
    applyOverlayRect(base, false);
  }

  function applyOverlayVisuals() {
    if (!panelEl) return;
    panelEl.style.setProperty('--tw-overlay-bg-alpha', String(clampVal(overlayBgAlpha, 0, 85) / 100));
    panelEl.style.setProperty('--tw-overlay-opacity', String(clampVal(overlayOpacity, 30, 100) / 100));
    panelEl.style.setProperty('--tw-overlay-font-size', clampVal(overlayFontSize, 11, 20) + 'px');
    panelEl.classList.toggle('tw-overlay-shadow', Boolean(overlayShadow));
    panelEl.classList.toggle('tw-overlay-locked', Boolean(isOverlay && overlayLocked));
    const lockBtn = panelEl.querySelector('#tw-overlay-lock-btn');
    if (lockBtn) lockBtn.classList.toggle('active', Boolean(overlayLocked));
  }

  function updateSubbarOpenClass() {
    if (!panelEl) return;
    const anyOpen = isSearchOpen || isSyncOpen || (isOverlay && isOverlaySettingsOpen);
    panelEl.classList.toggle('tw-subbar-open', anyOpen);
  }

  function preserveScrollReparent(panel, doMove) {
    const msgs = panel.querySelector('.tw-messages');
    const prevTop = msgs ? msgs.scrollTop : 0;
    doMove();
    if (msgs) {
      if (!isAutoScrollPaused && !searchQuery) {
        scrollToBottom(msgs);
      } else {
        msgs.scrollTop = prevTop;
        lastKnownScrollTop = msgs.scrollTop;
      }
    }
  }

  function mountOverlayPanel() {
    if (!panelEl || !isOverlay) return;
    const host = getOverlayHost();
    if (!host) return;
    if (panelEl.parentElement !== host) {
      preserveScrollReparent(panelEl, () => host.appendChild(panelEl));
    }
    clampOverlayToViewport();
  }

  function setOverlayLocked(locked) {
    overlayLocked = Boolean(locked);
    GM_setValue('overlayLocked', overlayLocked);
    if (overlayLocked) {
      hideReplyTip();
      if (isAutoScrollPaused) resumeAutoScroll();
      if (isOverlaySettingsOpen) {
        isOverlaySettingsOpen = false;
        panelEl?.querySelector('#tw-overlay-row')?.classList.add('tw-hidden');
        panelEl?.querySelector('#tw-overlay-settings-btn')?.classList.remove('active');
        updateSubbarOpenClass();
      }
    }
    applyOverlayVisuals();
    updateScrollPill();
  }

  function updateOverlayButtonsState() {
    const dockBtn = panelEl?.querySelector('#tw-overlay-dock-btn');
    if (dockBtn) dockBtn.classList.toggle('active', isOverlay);
    if (playerOverlayBtn) {
      playerOverlayBtn.classList.toggle('tw-active', isOverlay);
      playerOverlayBtn.title = isOverlay
        ? 'Ancrer le chat Twitch (quitter l\'overlay)'
        : 'Detacher le chat Twitch en overlay sur la video';
      playerOverlayBtn.setAttribute('aria-label', playerOverlayBtn.title);
    }
  }

  function setOverlay(enabled, opts = {}) {
    if (isMobile) return;
    const next = Boolean(enabled);
    const manual = Boolean(opts.manual);

    if (manual) {
      if (next) {
        overlayDismissedInTheater = false;
        if (!isTheaterMode()) {
          overlayManual = true;
          GM_setValue('overlayManual', true);
        }
      } else {
        overlayManual = false;
        GM_setValue('overlayManual', false);
        if (isTheaterMode()) overlayDismissedInTheater = true;
      }
    }

    if (isOverlay === next && panelEl) {
      if (isOverlay) mountOverlayPanel();
      updateOverlayButtonsState();
      return;
    }

    isOverlay = next;
    const panel = buildPanel();
    hideReplyTip();

    if (isOverlay) {
      if (isCollapsed) setCollapsed(false);
      panel.classList.add('tw-overlay');
      const toolbar = panel.querySelector('.tw-toolbar');
      if (toolbar) toolbar.title = 'Glisser pour deplacer le chat';
      applyOverlayVisuals();
      mountOverlayPanel();
      applyOverlayRect(overlayRect || getDefaultOverlayRect(), false);
      if (!isAutoScrollPaused && !searchQuery) scrollToBottom();
      if (!overlayLocked) {
        if (justOpenedTimer) clearTimeout(justOpenedTimer);
        panel.classList.add('tw-just-opened');
        justOpenedTimer = setTimeout(() => {
          panel.classList.remove('tw-just-opened');
          justOpenedTimer = null;
        }, 2000);
      }
    } else {
      if (justOpenedTimer) {
        clearTimeout(justOpenedTimer);
        justOpenedTimer = null;
      }
      panel.classList.remove('tw-overlay', 'tw-overlay-locked', 'tw-interacting', 'tw-dragging', 'tw-just-opened');
      panel.style.left = '';
      panel.style.top = '';
      panel.style.width = '';
      panel.style.height = '';
      if (isOverlaySettingsOpen) {
        isOverlaySettingsOpen = false;
        panel.querySelector('#tw-overlay-row')?.classList.add('tw-hidden');
        panel.querySelector('#tw-overlay-settings-btn')?.classList.remove('active');
      }
      const toolbar = panel.querySelector('.tw-toolbar');
      if (toolbar) toolbar.title = isCollapsed ? 'Cliquer pour ouvrir le chat' : 'Cliquer pour replier le chat';
      const point = findInsertionPoint(false) || findInsertionPoint(true);
      if (point) {
        preserveScrollReparent(panel, () => point.parent.insertBefore(panel, point.before));
      }
      panelHeight = 0;
      resizePanelToVideo();
      if (!isAutoScrollPaused && !searchQuery) scrollToBottom();
    }

    updateSubbarOpenClass();
    updateOverlayButtonsState();
    updateScrollPill();
  }

  function syncPlayerOverlayBtn() {
    if (isMobile) return;
    if (!panelAllowed) {
      if (playerOverlayBtn) {
        playerOverlayBtn.remove();
        playerOverlayBtn = null;
      }
      return;
    }
    const rightControls = document.querySelector('#movie_player .ytp-right-controls');
    if (!rightControls) return;

    if (!playerOverlayBtn) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'ytp-button tw-ytp-overlay-btn';
      btn.id = 'tw-ytp-overlay-btn';
      btn.appendChild(createSvg('M20 4H4c-1.1 0-2 .9-2 2v12c0 1.1.9 2 2 2h16c1.1 0 2-.9 2-2V6c0-1.1-.9-2-2-2zm0 14H4V6h16v12zm-2-9h-6v7h6V9zm-2 5h-2v-3h2v3z', 22));
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        setOverlay(!isOverlay, { manual: true });
      });
      playerOverlayBtn = btn;
    }

    if (!playerOverlayBtn.isConnected || !rightControls.contains(playerOverlayBtn)) {
      const sizeBtn = rightControls.querySelector('.ytp-size-button');
      if (sizeBtn && sizeBtn.parentElement) {
        sizeBtn.parentElement.insertBefore(playerOverlayBtn, sizeBtn);
      } else {
        rightControls.insertBefore(playerOverlayBtn, rightControls.firstChild);
      }
    }
    updateOverlayButtonsState();
  }

  function checkTheaterMode(initial = false) {
    if (isMobile || !panelAllowed) return;
    const theater = isTheaterMode();
    if (theater !== lastTheaterState || initial) {
      const wasTheater = lastTheaterState;
      lastTheaterState = theater;
      if (theater) {
        if (!wasTheater) overlayDismissedInTheater = false;
        if ((overlayAutoTheater && !overlayDismissedInTheater) || overlayManual) {
          if (!isOverlay) setOverlay(true, { manual: false });
        }
      } else {
        overlayDismissedInTheater = false;
        if (overlayManual) {
          if (!isOverlay) setOverlay(true, { manual: false });
        } else if (isOverlay && wasTheater) {
          setOverlay(false, { manual: false });
        }
      }
    }
  }

  function buildPanel() {
    if (panelEl) return panelEl;

    const panel = document.createElement('div');
    panel.id = 'tw-chat-panel';
    if (isMobile) panel.classList.add('tw-mobile');

    const headerStack = document.createElement('div');
    headerStack.className = 'tw-header-stack';

    const toolbar = document.createElement('div');
    toolbar.className = 'tw-toolbar';
    toolbar.title = 'Cliquer pour replier le chat';

    const dragGrip = document.createElement('span');
    dragGrip.className = 'tw-drag-grip';
    dragGrip.appendChild(createSvg('M11 18c0 1.1-.9 2-2 2s-2-.9-2-2 .9-2 2-2 2 .9 2 2zm-2-8c-1.1 0-2 .9-2 2s.9 2 2 2 2-.9 2-2-.9-2-2-2zm0-6c-1.1 0-2 .9-2 2s.9 2 2 2 2-.9 2-2-.9-2-2-2zm6 4c1.1 0 2-.9 2-2s-.9-2-2-2-2 .9-2 2 .9 2 2 2zm0 2c-1.1 0-2 .9-2 2s.9 2 2 2 2-.9 2-2-.9-2-2-2zm0 6c-1.1 0-2 .9-2 2s.9 2 2 2 2-.9 2-2-.9-2-2-2z', 14));
    toolbar.appendChild(dragGrip);

    const title = document.createElement('span');
    title.className = 'tw-toolbar-title';
    title.textContent = 'Twitch Chat';
    toolbar.appendChild(title);

    const actions = document.createElement('div');
    actions.className = 'tw-toolbar-actions';

    let overlaySettingsBtn = null;
    let overlayLockBtn = null;
    let overlayRow = null;

    if (!isMobile) {
      const overlayFloatBtn = document.createElement('button');
      overlayFloatBtn.className = 'tw-toolbar-btn tw-docked-only';
      overlayFloatBtn.id = 'tw-overlay-float-btn';
      overlayFloatBtn.title = 'Detacher le chat en overlay transparent sur la video';
      overlayFloatBtn.appendChild(createSvg('M19 11h-8v6h8v-6zm4 8V4.98C23 3.88 22.1 3 21 3H3c-1.1 0-2 .88-2 1.98V19c0 1.1.9 2 2 2h18c1.1 0 2-.9 2-2zm-2 .02H3V4.97h18v14.05z', 13));
      const ovLbl = document.createElement('span');
      ovLbl.className = 'tw-btn-lbl';
      ovLbl.textContent = 'Overlay';
      overlayFloatBtn.appendChild(ovLbl);
      overlayFloatBtn.addEventListener('click', () => setOverlay(true, { manual: true }));
      actions.appendChild(overlayFloatBtn);

      overlaySettingsBtn = document.createElement('button');
      overlaySettingsBtn.className = 'tw-toolbar-btn tw-overlay-only';
      overlaySettingsBtn.id = 'tw-overlay-settings-btn';
      overlaySettingsBtn.title = 'Apparence de l\'overlay (transparence, taille, ombre)';
      overlaySettingsBtn.appendChild(createSvg('M3 17v2h6v-2H3zM3 5v2h10V5H3zm10 16v-2h8v-2h-8v-2h-2v6h2zM7 9v2H3v2h4v2h2V9H7zm14 4v-2H11v2h10zm-6-4h2V7h4V5h-4V3h-2v6z', 13));
      actions.appendChild(overlaySettingsBtn);

      overlayLockBtn = document.createElement('button');
      overlayLockBtn.className = 'tw-toolbar-btn tw-overlay-only';
      overlayLockBtn.id = 'tw-overlay-lock-btn';
      overlayLockBtn.title = 'Verrouiller l\'overlay (clics traversants sur la video)';
      overlayLockBtn.appendChild(createSvg('M18 8h-1V6c0-2.76-2.24-5-5-5S7 3.24 7 6v2H6c-1.1 0-2 .9-2 2v10c0 1.1.9 2 2 2h12c1.1 0 2-.9 2-2V10c0-1.1-.9-2-2-2zm-6 9c-1.1 0-2-.9-2-2s.9-2 2-2 2 .9 2 2-.9 2-2 2zm3.1-9H8.9V6c0-1.71 1.39-3.1 3.1-3.1 1.71 0 3.1 1.39 3.1 3.1v2z', 13));
      overlayLockBtn.addEventListener('click', () => setOverlayLocked(!overlayLocked));
      actions.appendChild(overlayLockBtn);
    }

    const syncToggleBtn = document.createElement('button');
    syncToggleBtn.className = 'tw-toolbar-btn';
    syncToggleBtn.id = 'tw-sync-toggle-btn';
    syncToggleBtn.title = 'Synchronisation / Decalage';
    syncToggleBtn.appendChild(createSvg('M12 4V1L8 5l4 4V6c3.31 0 6 2.69 6 6 0 1.01-.25 1.97-.7 2.8l1.46 1.46A7.93 7.93 0 0 0 20 12c0-4.42-3.58-8-8-8zm0 14c-3.31 0-6-2.69-6-6 0-1.01.25-1.97.7-2.8L5.24 7.74A7.93 7.93 0 0 0 4 12c0 4.42 3.58 8 8 8v3l4-4-4-4v3z', 13));
    const syncLbl = document.createElement('span');
    syncLbl.className = 'tw-btn-lbl';
    syncLbl.textContent = 'Sync';
    syncToggleBtn.appendChild(syncLbl);
    actions.appendChild(syncToggleBtn);

    const searchToggleBtn = document.createElement('button');
    searchToggleBtn.className = 'tw-toolbar-btn';
    searchToggleBtn.id = 'tw-search-toggle-btn';
    searchToggleBtn.title = 'Rechercher dans le chat';
    searchToggleBtn.appendChild(createSvg('M15.5 14h-.79l-.28-.27A6.471 6.471 0 0 0 16 9.5 6.5 6.5 0 1 0 9.5 16c1.61 0 3.09-.59 4.23-1.57l.27.28v.79l5 4.99L20.49 19l-4.99-5zm-6 0C7.01 14 5 11.99 5 9.5S7.01 5 9.5 5 14 7.01 14 9.5 11.99 14 9.5 14z', 13));
    actions.appendChild(searchToggleBtn);

    if (!isMobile) {
      const overlayDockBtn = document.createElement('button');
      overlayDockBtn.className = 'tw-toolbar-btn tw-overlay-only';
      overlayDockBtn.id = 'tw-overlay-dock-btn';
      overlayDockBtn.title = 'Ancrer le chat (revenir a la position normale)';
      overlayDockBtn.appendChild(createSvg('M19 3H5c-1.1 0-2 .9-2 2v14c0 1.1.9 2 2 2h14c1.1 0 2-.9 2-2V5c0-1.1-.9-2-2-2zm-7 14H5V5h7v12zm7 0h-5V5h5v12z', 13));
      overlayDockBtn.addEventListener('click', () => setOverlay(false, { manual: true }));
      actions.appendChild(overlayDockBtn);
    }

    toolbar.appendChild(actions);

    const searchRow = document.createElement('div');
    searchRow.className = 'tw-subbar tw-hidden';
    searchRow.id = 'tw-search-row';

    const searchInput = document.createElement('input');
    searchInput.type = 'text';
    searchInput.id = 'tw-search-input';
    searchInput.placeholder = 'Rechercher dans tout le chat (pseudo ou texte)...';
    stopYtKeyPropagation(searchInput);
    searchRow.appendChild(searchInput);

    const searchCount = document.createElement('span');
    searchCount.id = 'tw-search-count';
    searchRow.appendChild(searchCount);

    const searchClearBtn = document.createElement('button');
    searchClearBtn.className = 'tw-subbar-btn';
    searchClearBtn.textContent = '\u2715';
    searchClearBtn.title = 'Fermer la recherche';
    searchRow.appendChild(searchClearBtn);

    const syncRow = document.createElement('div');
    syncRow.className = 'tw-subbar tw-hidden';
    syncRow.id = 'tw-sync-row';

    const offLabel = document.createElement('span');
    offLabel.style.color = '#aaa';
    offLabel.textContent = 'Decalage (ms):';
    syncRow.appendChild(offLabel);

    const nudgeMinusBtn = document.createElement('button');
    nudgeMinusBtn.className = 'tw-subbar-btn';
    nudgeMinusBtn.textContent = '-1s';
    syncRow.appendChild(nudgeMinusBtn);

    const offsetInput = document.createElement('input');
    offsetInput.type = 'number';
    offsetInput.id = 'tw-offset-input';
    offsetInput.value = offsetMs;
    stopYtKeyPropagation(offsetInput);
    syncRow.appendChild(offsetInput);

    const nudgePlusBtn = document.createElement('button');
    nudgePlusBtn.className = 'tw-subbar-btn';
    nudgePlusBtn.textContent = '+1s';
    syncRow.appendChild(nudgePlusBtn);

    if (!isMobile) {
      overlayRow = document.createElement('div');
      overlayRow.className = 'tw-subbar tw-overlay-controls tw-hidden';
      overlayRow.id = 'tw-overlay-row';

      const makeSlider = (label, min, max, value, unit, onChange) => {
        const wrap = document.createElement('label');
        wrap.className = 'tw-ov-field';
        const txt = document.createElement('span');
        txt.textContent = label;
        const input = document.createElement('input');
        input.type = 'range';
        input.min = String(min);
        input.max = String(max);
        input.value = String(value);
        const valSpan = document.createElement('span');
        valSpan.className = 'tw-ov-val';
        valSpan.textContent = value + unit;
        input.addEventListener('input', () => {
          const n = parseInt(input.value, 10);
          valSpan.textContent = n + unit;
          onChange(n);
        });
        wrap.appendChild(txt);
        wrap.appendChild(input);
        wrap.appendChild(valSpan);
        return wrap;
      };

      overlayRow.appendChild(makeSlider('Fond', 0, 85, overlayBgAlpha, '%', (n) => {
        overlayBgAlpha = n;
        GM_setValue('overlayBgAlpha', n);
        applyOverlayVisuals();
      }));

      overlayRow.appendChild(makeSlider('Opacite', 30, 100, overlayOpacity, '%', (n) => {
        overlayOpacity = n;
        GM_setValue('overlayOpacity', n);
        applyOverlayVisuals();
      }));

      overlayRow.appendChild(makeSlider('Taille', 11, 20, overlayFontSize, 'px', (n) => {
        overlayFontSize = n;
        GM_setValue('overlayFontSize', n);
        applyOverlayVisuals();
        if (!isAutoScrollPaused && !searchQuery) scrollToBottom();
      }));

      const makeCheck = (label, checked, titleText, onChange) => {
        const lbl = document.createElement('label');
        lbl.className = 'tw-ov-check';
        lbl.title = titleText;
        const cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.checked = Boolean(checked);
        cb.addEventListener('change', () => onChange(cb.checked));
        lbl.appendChild(cb);
        lbl.appendChild(document.createTextNode(label));
        return lbl;
      };

      overlayRow.appendChild(makeCheck('Contour', overlayShadow, 'Ajouter une ombre / contour noir autour du texte pour la lisibilite', (v) => {
        overlayShadow = v;
        GM_setValue('overlayShadow', v);
        applyOverlayVisuals();
      }));

      overlayRow.appendChild(makeCheck('Auto theatre', overlayAutoTheater, 'Passer automatiquement en overlay quand la video est en mode theatre', (v) => {
        overlayAutoTheater = v;
        GM_setValue('overlayAutoTheater', v);
      }));

      const resetPosBtn = document.createElement('button');
      resetPosBtn.className = 'tw-subbar-btn';
      resetPosBtn.textContent = 'Replacer';
      resetPosBtn.title = 'Replacer le chat sur le bord droit du lecteur video';
      resetPosBtn.addEventListener('click', () => {
        const def = getDefaultOverlayRect();
        applyOverlayRect(def, true);
      });
      overlayRow.appendChild(resetPosBtn);
    }

    const fallbackNote = document.createElement('div');
    fallbackNote.className = 'tw-fallback-note tw-hidden';
    const fallbackText = document.createElement('span');
    fallbackText.className = 'tw-fallback-text';
    fallbackText.textContent = 'Le chat complet n\'est pas disponible. La VOD a été publiée avant le système de sauvegarde complet (pas de badges ni d\'emotes).';
    fallbackNote.appendChild(fallbackText);
    const fallbackCloseBtn = document.createElement('button');
    fallbackCloseBtn.className = 'tw-fallback-close';
    fallbackCloseBtn.textContent = '\u2715';
    fallbackCloseBtn.title = 'Fermer ce message';
    fallbackCloseBtn.addEventListener('click', () => fallbackNote.classList.add('tw-hidden'));
    fallbackNote.appendChild(fallbackCloseBtn);

    headerStack.appendChild(toolbar);
    headerStack.appendChild(searchRow);
    headerStack.appendChild(syncRow);
    if (overlayRow) headerStack.appendChild(overlayRow);
    headerStack.appendChild(fallbackNote);

    const msgs = document.createElement('div');
    msgs.className = 'tw-messages';

    const empty = document.createElement('div');
    empty.className = 'tw-empty';
    empty.textContent = statusMessage;
    msgs.appendChild(empty);

    const replyTip = document.createElement('div');
    replyTip.className = 'tw-reply-tip tw-hidden';

    const scrollPill = document.createElement('button');
    scrollPill.type = 'button';
    scrollPill.className = 'tw-scroll-pill tw-hidden';
    scrollPill.id = 'tw-scroll-pill';
    scrollPill.title = 'Vous n\'etes pas au dernier message – cliquer pour revenir tout en bas';
    scrollPill.appendChild(createSvg('M20 12l-1.41-1.41L13 16.17V4h-2v12.17l-5.58-5.59L4 12l8 8 8-8z', 13));
    const scrollPillText = document.createElement('span');
    scrollPillText.className = 'tw-scroll-pill-text';
    scrollPillText.textContent = 'Chat en pause \u00b7 Aller en bas';
    scrollPill.appendChild(scrollPillText);
    scrollPill.addEventListener('click', (e) => {
      e.stopPropagation();
      resumeAutoScroll();
    });

    panel.appendChild(headerStack);
    panel.appendChild(msgs);
    panel.appendChild(scrollPill);
    panel.appendChild(replyTip);

    if (!isMobile) {
      for (const dir of ['n', 's', 'e', 'w', 'ne', 'nw', 'se', 'sw']) {
        const h = document.createElement('div');
        h.className = 'tw-resize-handle tw-resize-' + dir;
        h.dataset.dir = dir;
        h.addEventListener('pointerdown', (e) => {
          if (!isOverlay || overlayLocked || e.button !== 0) return;
          e.preventDefault();
          e.stopPropagation();
          hideReplyTip();
          const startX = e.clientX;
          const startY = e.clientY;
          const orig = panel.getBoundingClientRect();
          panel.classList.add('tw-interacting');

          const onMove = (ev) => {
            const dx = ev.clientX - startX;
            const dy = ev.clientY - startY;
            const vw = window.innerWidth;
            const vh = window.innerHeight;
            const minW = 220;
            const minH = 140;
            let left = orig.left;
            let top = orig.top;
            let width = orig.width;
            let height = orig.height;

            if (dir.includes('e')) {
              width = clampVal(orig.width + dx, minW, vw - orig.left);
            }
            if (dir.includes('w')) {
              const newLeft = clampVal(orig.left + dx, 0, orig.right - minW);
              width = orig.right - newLeft;
              left = newLeft;
            }
            if (dir.includes('s')) {
              height = clampVal(orig.height + dy, minH, vh - orig.top);
            }
            if (dir.includes('n')) {
              const newTop = clampVal(orig.top + dy, 0, orig.bottom - minH);
              height = orig.bottom - newTop;
              top = newTop;
            }

            panel.style.left = Math.round(left) + 'px';
            panel.style.top = Math.round(top) + 'px';
            panel.style.width = Math.round(width) + 'px';
            panel.style.height = Math.round(height) + 'px';
          };

          const onUp = () => {
            window.removeEventListener('pointermove', onMove);
            window.removeEventListener('pointerup', onUp);
            window.removeEventListener('pointercancel', onUp);
            panel.classList.remove('tw-interacting');
            const finalRect = panel.getBoundingClientRect();
            applyOverlayRect({ x: finalRect.left, y: finalRect.top, w: finalRect.width, h: finalRect.height }, true);
            if (!isAutoScrollPaused && !searchQuery) scrollToBottom(msgs);
          };

          window.addEventListener('pointermove', onMove);
          window.addEventListener('pointerup', onUp);
          window.addEventListener('pointercancel', onUp);
        });
        panel.appendChild(h);
      }

      const cornerGrip = document.createElement('div');
      cornerGrip.className = 'tw-resize-corner';
      cornerGrip.appendChild(createSvg('M22 22H20V20H22V22ZM22 18H20V16H22V18ZM18 22H16V20H18V22ZM18 18H16V16H18V18ZM14 22H12V20H14V22ZM22 14H20V12H22V14Z', 12));
      panel.appendChild(cornerGrip);

      const unlockPill = document.createElement('button');
      unlockPill.type = 'button';
      unlockPill.className = 'tw-unlock-pill';
      unlockPill.title = 'Deverrouiller le chat overlay';
      unlockPill.appendChild(createSvg('M12 17c1.1 0 2-.9 2-2s-.9-2-2-2-2 .9-2 2 .9 2 2 2zm6-9h-1V6c0-2.76-2.24-5-5-5S7 3.24 7 6h1.9c0-1.71 1.39-3.1 3.1-3.1 1.71 0 3.1 1.39 3.1 3.1v2H6c-1.1 0-2 .9-2 2v10c0 1.1.9 2 2 2h12c1.1 0 2-.9 2-2V10c0-1.1-.9-2-2-2zm0 12H6V10h12v10z', 12));
      const unlockTxt = document.createElement('span');
      unlockTxt.textContent = 'Deverrouiller';
      unlockPill.appendChild(unlockTxt);
      unlockPill.addEventListener('click', (e) => {
        e.stopPropagation();
        setOverlayLocked(false);
      });
      panel.appendChild(unlockPill);

      toolbar.addEventListener('pointerdown', (e) => {
        if (!isOverlay || overlayLocked || e.button !== 0) return;
        if (e.target.closest('.tw-toolbar-actions')) return;
        e.preventDefault();
        e.stopPropagation();
        hideReplyTip();
        const startX = e.clientX;
        const startY = e.clientY;
        const orig = panel.getBoundingClientRect();
        let moved = false;

        const onMove = (ev) => {
          const dx = ev.clientX - startX;
          const dy = ev.clientY - startY;
          if (!moved && Math.hypot(dx, dy) > 3) {
            moved = true;
            panel.classList.add('tw-interacting', 'tw-dragging');
          }
          if (!moved) return;
          const nx = clampVal(orig.left + dx, 0, Math.max(0, window.innerWidth - orig.width));
          const ny = clampVal(orig.top + dy, 0, Math.max(0, window.innerHeight - orig.height));
          panel.style.left = Math.round(nx) + 'px';
          panel.style.top = Math.round(ny) + 'px';
        };

        const onUp = () => {
          window.removeEventListener('pointermove', onMove);
          window.removeEventListener('pointerup', onUp);
          window.removeEventListener('pointercancel', onUp);
          panel.classList.remove('tw-interacting', 'tw-dragging');
          if (moved) {
            const finalRect = panel.getBoundingClientRect();
            applyOverlayRect({ x: finalRect.left, y: finalRect.top, w: finalRect.width, h: finalRect.height }, true);
          }
        };

        window.addEventListener('pointermove', onMove);
        window.addEventListener('pointerup', onUp);
        window.addEventListener('pointercancel', onUp);
      });

      overlaySettingsBtn.addEventListener('click', () => {
        isOverlaySettingsOpen = !isOverlaySettingsOpen;
        overlayRow.classList.toggle('tw-hidden', !isOverlaySettingsOpen);
        overlaySettingsBtn.classList.toggle('active', isOverlaySettingsOpen);
        updateSubbarOpenClass();
      });
    }

    if (!panelAllowed) panel.classList.add('tw-hidden');

    msgs.addEventListener('wheel', (e) => {
      if (e.deltaY < 0) isProgrammaticScroll = false;
    }, { passive: true });

    msgs.addEventListener('touchstart', () => {
      isProgrammaticScroll = false;
    }, { passive: true });

    msgs.addEventListener('scroll', () => {
      hideReplyTip();
      if (searchQuery || !chatData) return;
      const curTop = msgs.scrollTop;
      const distFromBottom = msgs.scrollHeight - curTop - msgs.clientHeight;

      if (isAutoScrollPaused) {
        if (distFromBottom <= 24) {
          resumeAutoScroll();
        }
      } else if (!isProgrammaticScroll) {
        if (curTop < lastKnownScrollTop && distFromBottom > 32) {
          setAutoScrollPaused(true);
        }
      }
      lastKnownScrollTop = curTop;
    }, { passive: true });

    msgs.addEventListener('load', (e) => {
      if (e.target?.tagName === 'IMG' && !isAutoScrollPaused && !searchQuery) {
        scrollToBottom(msgs);
      }
    }, true);

    toolbar.addEventListener('click', (e) => {
      if (e.target.closest('.tw-toolbar-actions')) return;
      if (isOverlay) return;
      setCollapsed(!isCollapsed);
    });

    searchToggleBtn.addEventListener('click', () => {
      isSearchOpen = !isSearchOpen;
      searchRow.classList.toggle('tw-hidden', !isSearchOpen);
      searchToggleBtn.classList.toggle('active', isSearchOpen);
      updateSubbarOpenClass();
      if (isSearchOpen) {
        if (isCollapsed) setCollapsed(false);
        searchInput.focus();
      } else {
        exitSearchMode();
      }
    });

    searchInput.addEventListener('input', () => {
      if (searchTimer) clearTimeout(searchTimer);
      searchTimer = setTimeout(() => performSearch(searchInput.value), 200);
    });

    searchClearBtn.addEventListener('click', () => {
      isSearchOpen = false;
      searchRow.classList.add('tw-hidden');
      searchToggleBtn.classList.remove('active');
      updateSubbarOpenClass();
      exitSearchMode();
    });

    syncToggleBtn.addEventListener('click', () => {
      isSyncOpen = !isSyncOpen;
      syncRow.classList.toggle('tw-hidden', !isSyncOpen);
      syncToggleBtn.classList.toggle('active', isSyncOpen);
      updateSubbarOpenClass();
      if (isSyncOpen && isCollapsed) setCollapsed(false);
    });

    function saveOffset(val, syncInput = false) {
      offsetMs = val;
      if (syncInput) offsetInput.value = offsetMs;
      GM_setValue('offsetMs', offsetMs);
      applyOffsetSync();
    }

    offsetInput.addEventListener('input', () => {
      if (offsetInput.validity?.badInput) return;
      const raw = offsetInput.value.trim();
      if (raw === '-') return;
      if (raw === '') return saveOffset(0);
      const parsed = parseInt(raw, 10);
      if (!isNaN(parsed)) saveOffset(parsed);
    });

    offsetInput.addEventListener('blur', () => {
      const parsed = parseInt(offsetInput.value, 10);
      offsetMs = isNaN(parsed) ? 0 : parsed;
      offsetInput.value = offsetMs;
      GM_setValue('offsetMs', offsetMs);
    });

    nudgeMinusBtn.addEventListener('click', () => saveOffset((parseInt(offsetInput.value, 10) || 0) - 1000, true));
    nudgePlusBtn.addEventListener('click', () => saveOffset((parseInt(offsetInput.value, 10) || 0) + 1000, true));

    panelEl = panel;
    applyOverlayVisuals();
    return panel;
  }

  function injectPanel() {
    try {
      const panel = buildPanel();
      if (isOverlay && !isMobile) {
        mountOverlayPanel();
        panel.classList.toggle('tw-hidden', !panelAllowed);
        syncPlayerOverlayBtn();
        return true;
      }

      const point = findInsertionPoint();
      if (!point) return false;

      if (panel.parentElement !== point.parent || (point.before && point.before !== panel && panel.nextSibling !== point.before)) {
        preserveScrollReparent(panel, () => point.parent.insertBefore(panel, point.before));
      }
      panel.classList.toggle('tw-hidden', !panelAllowed);
      syncPlayerOverlayBtn();
      return true;
    } catch (e) {
      console.error('[TwChat] injectPanel error:', e);
      return false;
    }
  }

  // Search Engine
  function performSearch(rawQuery) {
    const q = (rawQuery || '').trim().toLowerCase();
    searchQuery = q;
    panelEl?.classList.toggle('tw-searching', Boolean(q));
    hideReplyTip();
    updateScrollPill();

    const searchCount = panelEl?.querySelector('#tw-search-count');
    if (!q) {
      if (searchCount) searchCount.textContent = '';
      searchMatches = [];
      searchRenderedCount = 0;
      if (chatData) {
        const video = document.querySelector('video');
        syncToTime(video ? video.currentTime : 0, true);
      } else {
        showEmptyState(statusMessage);
      }
      return;
    }

    if (!chatData || allMessages.length === 0) {
      if (searchCount) searchCount.textContent = '0';
      showEmptyState('Aucun chat charge.');
      return;
    }

    const matches = [];
    for (let i = 0; i < allMessages.length; i++) {
      if (allMessages[i]._searchLower.includes(q)) matches.push(i);
    }

    searchMatches = matches;
    searchRenderedCount = 0;
    if (searchCount) {
      searchCount.textContent = `${matches.length} resultat${matches.length > 1 ? 's' : ''}`;
    }

    const container = panelEl?.querySelector('.tw-messages');
    if (!container) return;
    container.textContent = '';

    if (matches.length === 0) {
      showEmptyState(`Aucun message trouve pour "${rawQuery.trim()}"`);
      return;
    }

    renderMoreSearchResults();
    container.scrollTop = 0;
  }

  function renderMoreSearchResults() {
    const container = panelEl?.querySelector('.tw-messages');
    if (!container) return;

    container.querySelector('.tw-more-btn')?.remove();

    const end = Math.min(searchRenderedCount + 150, searchMatches.length);
    const frag = document.createDocumentFragment();
    for (let i = searchRenderedCount; i < end; i++) {
      const idx = searchMatches[i];
      frag.appendChild(createMessageEl(allMessages[idx], idx, { showTime: true, animate: false }));
    }
    searchRenderedCount = end;

    if (searchRenderedCount < searchMatches.length) {
      const moreBtn = document.createElement('button');
      moreBtn.className = 'tw-more-btn';
      moreBtn.textContent = `Afficher ${Math.min(150, searchMatches.length - searchRenderedCount)} resultats suivants (${searchRenderedCount} / ${searchMatches.length})`;
      moreBtn.addEventListener('click', renderMoreSearchResults);
      frag.appendChild(moreBtn);
    }

    container.appendChild(frag);
  }

  function exitSearchMode() {
    resetSearchState();
    performSearch('');
  }

  // Fetch Chat
  function fetchChatUrl(url) {
    if (!url) return;
    showEmptyState('Chargement du chat...');
    GM_xmlhttpRequest({
      method: 'GET',
      url: url,
      responseType: 'arraybuffer',
      onload: async (res) => {
        if (res.status < 200 || res.status >= 300) {
          console.warn('[TwChat] HTTP error:', res.status, url);
          showEmptyState('Erreur HTTP ' + res.status);
          return;
        }
        try {
          const buf = new Uint8Array(res.response);
          let jsonText;
          if (buf.length >= 2 && buf[0] === 0x1f && buf[1] === 0x8b) {
            const ds = new DecompressionStream('gzip');
            const stream = new Response(buf).body.pipeThrough(ds);
            jsonText = await new Response(stream).text();
          } else {
            jsonText = new TextDecoder('utf-8').decode(buf);
          }
          loadChat(JSON.parse(jsonText));
        } catch (e) {
          console.error('[TwChat] Parse error:', e);
          showEmptyState('Fichier chat invalide.');
        }
      },
      onerror: () => showEmptyState('Impossible de telecharger le chat.'),
      ontimeout: () => showEmptyState('Delai depasse pour le chat.'),
      timeout: 30000
    });
  }

  // Subtitle Chat Fallback
  function decodeHtmlEntities(str) {
    const map = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", '#39': "'", nbsp: ' ' };
    return str.replace(/&(#x?[0-9a-fA-F]+|[a-zA-Z0-9]+);/g, (m, ent) => {
      if (map[ent]) return map[ent];
      const cp = ent.startsWith('#x')
        ? parseInt(ent.slice(2), 16)
        : (ent.startsWith('#') ? parseInt(ent.slice(1), 10) : -1);
      return cp > 0 && cp <= 0x10ffff ? String.fromCodePoint(cp) : m;
    });
  }

  function parseSubtitlePayload(text) {
    if (!text) return [];
    const trimmed = text.trimStart();
    if (trimmed.startsWith('{')) {
      try {
        const json = JSON.parse(trimmed);
        if (Array.isArray(json?.events)) {
          const cues = [];
          for (const ev of json.events) {
            if (!Array.isArray(ev.segs) || ev.tStartMs == null) continue;
            const raw = ev.segs.map(s => s.utf8 || '').join('');
            const lines = raw.split(/\r?\n/).map(l => l.trim()).filter(Boolean);
            if (lines.length === 0) continue;
            const startSec = ev.tStartMs / 1000;
            cues.push({ startSec, endSec: startSec + (ev.dDurationMs || 0) / 1000, lines });
          }
          return cues;
        }
      } catch {}
    }

    const cues = [];
    const parseXml = (re, msScale) => {
      let m;
      while ((m = re.exec(text)) !== null) {
        const startSec = parseFloat(m[1]) / msScale;
        const dur = m[2] ? parseFloat(m[2]) / msScale : 0;
        const raw = decodeHtmlEntities(m[3].replace(/<[^>]+>/g, ''));
        const lines = raw.split(/\r?\n/).map(l => l.trim()).filter(Boolean);
        if (!isNaN(startSec) && lines.length > 0) {
          cues.push({ startSec, endSec: startSec + (isNaN(dur) ? 0 : dur), lines });
        }
      }
    };
    parseXml(/<text\s+[^>]*start="([^"]+)"(?:[^>]*dur="([^"]+)")?[^>]*>([\s\S]*?)<\/text>/g, 1);
    if (cues.length === 0) {
      parseXml(/<p\s+[^>]*t="([^"]+)"(?:[^>]*d="([^"]+)")?[^>]*>([\s\S]*?)<\/p>/g, 1000);
    }
    return cues;
  }

  function cuesToVodComments(cues) {
    cues.sort((a, b) => a.startSec - b.startSec);
    const comments = [];
    let prevLines = [];
    let prevEnd = -1;
    let chatLineCount = 0;
    let totalCount = 0;

    for (const cue of cues) {
      let overlap = 0;
      if (cue.startSec <= prevEnd + 1.5) {
        const maxK = Math.min(prevLines.length, cue.lines.length);
        for (let k = maxK; k >= 1; k--) {
          let match = true;
          for (let i = 0; i < k; i++) {
            if (prevLines[prevLines.length - k + i] !== cue.lines[i]) {
              match = false;
              break;
            }
          }
          if (match) {
            overlap = k;
            break;
          }
        }
      }

      for (let i = overlap; i < cue.lines.length; i++) {
        const line = cue.lines[i];
        totalCount++;
        const m = line.match(/^([^:]{1,32}):\s+(.+)$/);
        let author = 'Chat';
        let body = line;
        if (m && !/^https?$/i.test(m[1])) {
          author = m[1].trim();
          body = m[2];
          chatLineCount++;
        }
        comments.push({
          _id: 'sub_' + comments.length,
          content_offset_seconds: cue.startSec,
          commenter: { display_name: author },
          message: { body }
        });
      }

      prevLines = cue.lines;
      prevEnd = cue.endSec;
    }

    if (totalCount === 0 || chatLineCount < Math.min(3, totalCount) || chatLineCount / totalCount < 0.3) {
      return null;
    }
    return comments;
  }

  async function fetchCaptionCuesFromUrl(rawUrl) {
    if (!rawUrl) return null;
    const u = new URL(rawUrl, location.origin);
    const sameOriginBase = location.origin + u.pathname + u.search;
    const variants = sameOriginBase.includes('fmt=')
      ? [sameOriginBase]
      : [sameOriginBase + '&fmt=json3', sameOriginBase];

    for (const url of variants) {
      try {
        const res = await fetch(url, { credentials: 'same-origin' });
        if (!res.ok) continue;
        const text = await res.text();
        if (!text) continue;
        const cues = parseSubtitlePayload(text);
        if (cues.length > 0) return cues;
      } catch {}
    }
    return null;
  }

  async function fetchAndroidCaptionTracks(videoId) {
    try {
      const res = await fetch(location.origin + '/youtubei/v1/player?prettyPrint=false', {
        method: 'POST',
        credentials: 'omit',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          context: { client: { clientName: 'ANDROID', clientVersion: '20.10.38' } },
          videoId
        })
      });
      if (!res.ok) return null;
      const data = await res.json();
      return data?.captions?.playerCaptionsTracklistRenderer?.captionTracks || null;
    } catch {
      return null;
    }
  }

  function pickManualTrack(tracks) {
    if (!Array.isArray(tracks) || tracks.length === 0) return null;
    const manual = tracks.filter(t => t.kind !== 'asr' && t.baseUrl);
    if (manual.length === 0) return null;
    return manual.find(t => (t.languageCode || '').startsWith('fr')) || manual[0];
  }

  async function trySubtitleFallback(videoId) {
    const pageTracks = getCaptionTracks(videoId);
    if (Array.isArray(pageTracks) && !pickManualTrack(pageTracks)) {
      showEmptyState('Aucun chat associe a cette video.');
      return;
    }

    showEmptyState('Recherche des sous-titres chat...');
    let cues = null;

    try {
      const perfUrls = performance.getEntriesByType('resource')
        .map(e => e.name)
        .filter(n => n.includes('/api/timedtext') && n.includes('v=' + videoId) && !n.includes('kind=asr'));
      for (let i = perfUrls.length - 1; i >= 0; i--) {
        cues = await fetchCaptionCuesFromUrl(perfUrls[i]);
        if (cues) break;
      }
    } catch {}
    if (getVideoId() !== videoId) return;

    if (!cues) {
      const androidTracks = await fetchAndroidCaptionTracks(videoId);
      if (getVideoId() !== videoId) return;
      const track = pickManualTrack(androidTracks);
      if (track) cues = await fetchCaptionCuesFromUrl(track.baseUrl);
    }
    if (getVideoId() !== videoId) return;

    if (!cues) {
      const webTrack = pickManualTrack(pageTracks);
      if (webTrack) cues = await fetchCaptionCuesFromUrl(webTrack.baseUrl);
    }
    if (getVideoId() !== videoId) return;

    const comments = cues ? cuesToVodComments(cues) : null;
    if (comments) {
      loadChat({
        channel: detectStreamerFromDesc(videoId),
        _isSubtitleFallback: true,
        comments
      });
    } else {
      showEmptyState('Aucun chat associe a cette video.');
    }
  }

  // Detection chaine
  function getVideoId() {
    if (!isWatchPage()) return null;
    return new URLSearchParams(location.search).get('v');
  }

  function cleanChannelStr(str) {
    if (!str) return '';
    return String(str)
      .trim()
      .toLowerCase()
      .replace(/^https?:\/\/(www\.|m\.)?youtube\.com/, '')
      .replace(/^\/+/, '')
      .replace(/^channel\//, '')
      .replace(/^@/, '');
  }

  function extractBalancedJson(str, startIdx) {
    const open = str[startIdx];
    const close = open === '[' ? ']' : '}';
    if (open !== '{' && open !== '[') return null;
    let depth = 0;
    let inStr = false;
    let esc = false;
    const limit = Math.min(str.length, startIdx + 100000);
    for (let i = startIdx; i < limit; i++) {
      const ch = str[i];
      if (esc) { esc = false; continue; }
      if (ch === '\\') { esc = true; continue; }
      if (ch === '"') { inStr = !inStr; continue; }
      if (inStr) continue;
      if (ch === open) depth++;
      else if (ch === close && --depth === 0) return str.slice(startIdx, i + 1);
    }
    return null;
  }

  async function fetchMobileVideoDetails(videoId) {
    if (navDetailsCache[videoId]) return true;
    try {
      const res = await fetch('/watch?v=' + encodeURIComponent(videoId), { credentials: 'same-origin' });
      if (!res.ok) return false;
      const html = await res.text();

      let rawVd = null;
      let rawTracks = null;
      const plainIdx = html.indexOf('"videoDetails":{');
      if (plainIdx !== -1) {
        rawVd = extractBalancedJson(html, plainIdx + '"videoDetails":'.length);
        const trIdx = html.indexOf('"captionTracks":[');
        if (trIdx !== -1) rawTracks = extractBalancedJson(html, trIdx + '"captionTracks":'.length);
      } else {
        const unesc = s => s.replace(/\\(?:x([0-9a-fA-F]{2})|\\|')/g, (m, hex) => (hex ? String.fromCharCode(parseInt(hex, 16)) : m[1]));
        const escIdx = html.indexOf('\\x22videoDetails\\x22:\\x7b');
        if (escIdx !== -1) {
          rawVd = extractBalancedJson(unesc(html.slice(escIdx + '\\x22videoDetails\\x22:'.length, escIdx + 140000)), 0);
        }
        const escTrIdx = html.indexOf('\\x22captionTracks\\x22:\\x5b');
        if (escTrIdx !== -1) {
          rawTracks = extractBalancedJson(unesc(html.slice(escTrIdx + '\\x22captionTracks\\x22:'.length, escTrIdx + 30000)), 0);
        }
      }

      if (rawVd) {
        const vd = JSON.parse(rawVd);
        if (vd?.videoId === videoId) {
          let captionTracks = null;
          if (rawTracks) {
            try { captionTracks = JSON.parse(rawTracks); } catch {}
          }
          navDetailsCache[videoId] = { videoDetails: vd, captionTracks };
          return true;
        }
      }
    } catch (e) {
      console.warn('[TwChat] mobile videoDetails fetch failed:', e);
    }
    return false;
  }

  function getPlayerResponseSources(videoId) {
    const sources = [];
    if (navDetailsCache[videoId]) sources.push(navDetailsCache[videoId]);
    const pushPr = (pr) => {
      if (pr?.videoDetails?.videoId === videoId) {
        sources.push({
          videoDetails: pr.videoDetails,
          captionTracks: pr.captions?.playerCaptionsTracklistRenderer?.captionTracks || null,
          ownerProfileUrl: pr.microformat?.playerMicroformatRenderer?.ownerProfileUrl || ''
        });
      }
    };
    try {
      const player = document.querySelector('#movie_player');
      pushPr((player?.wrappedJSObject || player)?.getPlayerResponse?.());
    } catch {}
    try {
      const flexy = document.querySelector('ytd-watch-flexy');
      pushPr((flexy?.wrappedJSObject || flexy)?.playerData);
    } catch {}
    try {
      const pageWin = window.wrappedJSObject || window;
      pushPr(pageWin.ytInitialPlayerResponse);
    } catch {}
    return sources;
  }

  function getCaptionTracks(videoId) {
    for (const s of getPlayerResponseSources(videoId)) {
      if (Array.isArray(s.captionTracks)) return s.captionTracks;
    }
    return null;
  }

  function getChannelCandidates(videoId) {
    const candidates = [];
    for (const s of getPlayerResponseSources(videoId)) {
      if (s.videoDetails?.channelId) candidates.push(s.videoDetails.channelId);
      if (s.videoDetails?.author) candidates.push(s.videoDetails.author);
      if (s.ownerProfileUrl) candidates.push(s.ownerProfileUrl);
    }
    const ownerSelectors = isMobile
      ? 'ytm-slim-owner-renderer a[href], ytm-channel-bar-renderer a[href]'
      : 'ytd-watch-metadata #owner a[href]';
    const ownerLinks = document.querySelectorAll(ownerSelectors);
    for (const a of ownerLinks) {
      const href = a.getAttribute('href') || '';
      const txt = a.textContent.trim();
      if (href) candidates.push(href);
      if (txt) candidates.push(txt);
    }
    return {
      candidates: candidates.map(cleanChannelStr).filter(Boolean),
      hasDomOwner: ownerLinks.length > 0
    };
  }

  function isMyChannel(videoId) {
    const { candidates, hasDomOwner } = getChannelCandidates(videoId);
    if (candidates.includes('squircleunderscore')) return true;
    if (!hasDomOwner) return null;
    console.log('[TwChat] Chaine ignoree:', candidates, 'attendu: squircleunderscore');
    return false;
  }

  function getFullDescription(videoId) {
    for (const s of getPlayerResponseSources(videoId)) {
      if (s.videoDetails?.shortDescription) return s.videoDetails.shortDescription;
    }
    if (isMobile) {
      return (
        document.querySelector('ytm-structured-description-content-renderer')?.textContent ||
        document.querySelector('ytm-expandable-video-description-body-renderer')?.textContent ||
        ''
      );
    }
    return (
      document.querySelector('ytd-watch-metadata #description-inline-expander #expanded')?.textContent ||
      document.querySelector('ytd-watch-metadata #description-inline-expander')?.textContent ||
      ''
    );
  }

  function detectStreamerFromDesc(videoId) {
    const desc = getFullDescription(videoId);
    const m = desc.match(/streamer[ \t*_~]*(?:[:\-][ \t*_~]*)?([A-Za-z0-9_]+)/i);
    return m ? m[1] : '';
  }

  function runAutoDetect(videoId, attempts = 25) {
    if (detectTimer) {
      clearTimeout(detectTimer);
      detectTimer = null;
    }
    if (getVideoId() !== videoId) return;

    if (!isMobile) {
      const flexyVid = document.querySelector('ytd-watch-flexy')?.getAttribute('video-id');
      if (flexyVid && flexyVid !== videoId) {
        if (attempts > 0) detectTimer = setTimeout(() => runAutoDetect(videoId, attempts - 1), 400);
        return;
      }
    } else if (getPlayerResponseSources(videoId).length === 0) {
      if (!mobileFetchStarted.has(videoId)) {
        mobileFetchStarted.add(videoId);
        fetchMobileVideoDetails(videoId).then((found) => {
          if (found && getVideoId() === videoId && fetchedForVideoId !== videoId) {
            runAutoDetect(videoId, 15);
          }
        });
      }
      if (attempts > 20) {
        detectTimer = setTimeout(() => runAutoDetect(videoId, attempts - 1), 400);
        return;
      }
    }

    const mine = isMyChannel(videoId);
    if (mine === null || (!isOverlay && !document.fullscreenElement && !findInsertionPoint())) {
      if (attempts > 0) {
        detectTimer = setTimeout(() => runAutoDetect(videoId, attempts - 1), 400);
      }
      return;
    }

    if (!mine) {
      panelAllowed = false;
      panelEl?.classList.add('tw-hidden');
      syncPlayerOverlayBtn();
      return;
    }

    panelAllowed = true;
    injectPanel();
    checkTheaterMode(true);

    if (fetchedForVideoId === videoId) return;

    const desc = getFullDescription(videoId);
    const match = desc.match(/\[TwChat:([^\]]+)\]/);
    const hasFullPlayerDesc = getPlayerResponseSources(videoId).some(s => Boolean(s.videoDetails?.shortDescription));

    if (match) {
      fetchedForVideoId = videoId;
      const ref = match[1].trim();
      const chatUrl = ref.startsWith('http')
        ? ref
        : 'https://github.com/SquircleUnderscore/twitch-chats/releases/download/' + ref;
      fetchChatUrl(chatUrl);
    } else if (!hasFullPlayerDesc && attempts > 15) {
      detectTimer = setTimeout(() => runAutoDetect(videoId, attempts - 1), 500);
    } else {
      fetchedForVideoId = videoId;
      trySubtitleFallback(videoId);
    }
  }

  // ─── Fast Sync Engine ───────────────────────────────────────────────
  function findEndIndex(adjustedTime) {
    let lo = 0;
    let hi = allMessages.length;
    const threshold = adjustedTime + 0.1;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      const t = allMessages[mid]._t;
      if (t == null || t <= threshold) {
        lo = mid + 1;
      } else {
        hi = mid;
      }
    }
    return lo;
  }

  function applyOffsetSync() {
    if (!chatData) return;
    if (searchQuery) {
      performSearch(searchQuery);
      return;
    }
    const video = document.querySelector('video');
    syncToTime(video ? video.currentTime : 0, true);
  }

  function syncToTime(currentTime, forceReset = false) {
    if (!chatData || searchQuery) return;
    const container = panelEl?.querySelector('.tw-messages');
    if (!container) return;

    const endIdx = findEndIndex(currentTime - offsetMs / 1000);

    if (forceReset || (endIdx - shownIndex > 40)) {
      const startIdx = Math.max(0, endIdx - 80);
      container.textContent = '';
      const frag = document.createDocumentFragment();
      for (let i = startIdx; i < endIdx; i++) {
        frag.appendChild(createMessageEl(allMessages[i], i, { animate: false }));
      }
      container.appendChild(frag);
      shownIndex = endIdx;
      setAutoScrollPaused(false);
      scrollToBottom(container);
      return;
    }

    if (endIdx < shownIndex) {
      while (container.lastElementChild) {
        const midx = parseInt(container.lastElementChild.dataset.midx, 10);
        if (isNaN(midx) || midx >= endIdx) {
          container.removeChild(container.lastElementChild);
        } else {
          break;
        }
      }
      if (container.childElementCount === 0 && endIdx > 0) {
        const startIdx = Math.max(0, endIdx - 80);
        const frag = document.createDocumentFragment();
        for (let i = startIdx; i < endIdx; i++) {
          frag.appendChild(createMessageEl(allMessages[i], i, { animate: false }));
        }
        container.appendChild(frag);
      }
      shownIndex = endIdx;
      setAutoScrollPaused(false);
      scrollToBottom(container);
      return;
    }

    if (endIdx > shownIndex) {
      const addedCount = endIdx - shownIndex;
      const shouldAnimate = addedCount <= 6;

      if (container.firstElementChild?.classList.contains('tw-empty')) {
        container.textContent = '';
      }

      const frag = document.createDocumentFragment();
      for (let i = shownIndex; i < endIdx; i++) {
        frag.appendChild(createMessageEl(allMessages[i], i, { animate: shouldAnimate }));
      }
      container.appendChild(frag);
      shownIndex = endIdx;

      if (!isAutoScrollPaused) {
        isProgrammaticScroll = true;
        while (container.childElementCount > 150) {
          container.removeChild(container.firstElementChild);
        }
        scrollToBottom(container);
      } else {
        unreadCount += addedCount;
        while (container.childElementCount > 400) {
          const first = container.firstElementChild;
          const h = first.offsetHeight || 0;
          container.removeChild(first);
          if (h > 0) {
            isProgrammaticScroll = true;
            container.scrollTop = Math.max(0, container.scrollTop - h);
            lastKnownScrollTop = container.scrollTop;
          }
        }
        updateScrollPill();
      }
    }
  }

  function resizePanelToVideo() {
    if (!panelEl || panelEl.classList.contains('tw-hidden') || isCollapsed || isOverlay) return;
    const el = document.querySelector('#movie_player') || document.querySelector('video');
    if (!el || el.clientHeight < 50) return;

    let h;
    if (isMobile) {
      h = Math.max(280, Math.min(window.innerHeight - el.clientHeight - 90, 420));
    } else {
      const inSidebar = panelEl.parentElement && (panelEl.parentElement.id === 'secondary-inner' || panelEl.parentElement.id === 'secondary');
      h = inSidebar ? el.clientHeight : Math.min(el.clientHeight, 420);
    }

    if (h > 100 && Math.abs(h - panelHeight) > 4) {
      panelHeight = h;
      panelEl.style.height = h + 'px';
      if (!isAutoScrollPaused && !searchQuery) scrollToBottom();
    }
  }

  function syncTick() {
    if (location.href !== lastHref) {
      handleNavigation();
    }

    if (panelAllowed) {
      if (!panelEl || !panelEl.isConnected) {
        injectPanel();
      }
      syncPlayerOverlayBtn();
      checkTheaterMode(false);
    }

    if (panelEl && !panelEl.classList.contains('tw-hidden') && !isCollapsed) {
      resizePanelToVideo();

      if (chatData) {
        const video = document.querySelector('video');
        if (video) {
          const t = video.currentTime;
          if (!video.paused || Math.abs(t - lastVideoTime) > 0.25) {
            syncToTime(t, false);
          }
          lastVideoTime = t;
        }
      }
    }
  }

  // YouTube SPA navigation
  function isWatchPage() {
    return location.pathname === '/watch' && Boolean(new URLSearchParams(location.search).get('v'));
  }

  function handleNavigation() {
    lastHref = location.href;
    if (!isWatchPage()) {
      currentVideoId = null;
      fetchedForVideoId = null;
      panelAllowed = false;
      overlayDismissedInTheater = false;
      if (detectTimer) {
        clearTimeout(detectTimer);
        detectTimer = null;
      }
      clearChat();
      panelEl?.classList.add('tw-hidden');
      syncPlayerOverlayBtn();
      return;
    }

    const vid = getVideoId();
    if (!vid) return;

    if (vid !== currentVideoId) {
      currentVideoId = vid;
      fetchedForVideoId = null;
      panelAllowed = false;
      overlayDismissedInTheater = false;
      if (detectTimer) {
        clearTimeout(detectTimer);
        detectTimer = null;
      }
      clearChat('En attente du chat...');
      panelEl?.classList.add('tw-hidden');
      syncPlayerOverlayBtn();
      runAutoDetect(vid);
    } else if (panelAllowed) {
      injectPanel();
    }
  }

  function onNavEvent(e) {
    const pr = e?.detail?.response?.playerResponse || e?.detail?.playerResponse;
    if (pr?.videoDetails?.videoId) {
      navDetailsCache[pr.videoDetails.videoId] = {
        videoDetails: pr.videoDetails,
        captionTracks: pr.captions?.playerCaptionsTracklistRenderer?.captionTracks || null,
        ownerProfileUrl: pr.microformat?.playerMicroformatRenderer?.ownerProfileUrl || ''
      };
    }
    setTimeout(handleNavigation, 200);
  }

  window.addEventListener('yt-navigate-finish', onNavEvent);
  window.addEventListener('state-navigateend', onNavEvent);
  window.addEventListener('popstate', () => setTimeout(handleNavigation, 200));

  document.addEventListener('fullscreenchange', () => {
    if (panelAllowed && isOverlay) {
      mountOverlayPanel();
    }
  });

  window.addEventListener('resize', () => {
    if (!panelAllowed) return;
    if (isOverlay) {
      clampOverlayToViewport();
    } else {
      injectPanel();
    }
  });

  // Init
  function init() {
    handleNavigation();
    setInterval(syncTick, 200);
  }

  if (document.readyState === 'complete' || document.readyState === 'interactive') {
    init();
  } else {
    document.addEventListener('DOMContentLoaded', init);
  }
})();