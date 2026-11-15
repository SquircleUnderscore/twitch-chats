// ==UserScript==
// @name         Zawa Chat Sync for YouTube
// @version      2.1.0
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
    '#tw-chat-panel.tw-collapsed .tw-toolbar{border-bottom:none}',
    '#tw-chat-panel.tw-collapsed .tw-subbar,#tw-chat-panel.tw-collapsed .tw-fallback-note,#tw-chat-panel.tw-collapsed .tw-messages{display:none!important}',
    '#tw-chat-panel .tw-toolbar{display:flex;align-items:center;justify-content:space-between;padding:7px 10px;background:#18181b;border-bottom:1px solid var(--tw-border);flex-shrink:0;gap:8px;cursor:pointer}',
    '#tw-chat-panel.tw-mobile .tw-toolbar{padding:8px 10px}',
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
    '#tw-chat-panel .tw-more-btn:hover{background:#3a3a3d}'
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
  let searchQuery = '';
  let searchMatches = [];
  let searchRenderedCount = 0;
  let searchTimer = null;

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

  function findInsertionPoint() {
    if (isMobile) {
      const meta = document.querySelector('ytm-slim-video-metadata-section-renderer');
      if (isElementVisible(meta) && meta.parentElement) {
        return { parent: meta.parentElement, before: meta.nextSibling };
      }
      const watchNext = document.querySelector('ytm-single-column-watch-next-results-renderer');
      if (isElementVisible(watchNext)) {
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
      if (isElementVisible(el)) return { parent: el, before: el.firstChild };
    }
    return null;
  }

  function setCollapsed(collapsed) {
    isCollapsed = collapsed;
    if (!panelEl) return;
    if (isCollapsed) hideReplyTip();
    panelEl.classList.toggle('tw-collapsed', isCollapsed);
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

  function buildPanel() {
    if (panelEl) return panelEl;

    const panel = document.createElement('div');
    panel.id = 'tw-chat-panel';
    if (isMobile) panel.classList.add('tw-mobile');

    const toolbar = document.createElement('div');
    toolbar.className = 'tw-toolbar';
    toolbar.title = 'Cliquer pour replier le chat';

    const title = document.createElement('span');
    title.className = 'tw-toolbar-title';
    title.textContent = 'Twitch Chat';
    toolbar.appendChild(title);

    const actions = document.createElement('div');
    actions.className = 'tw-toolbar-actions';

    const syncToggleBtn = document.createElement('button');
    syncToggleBtn.className = 'tw-toolbar-btn';
    syncToggleBtn.id = 'tw-sync-toggle-btn';
    syncToggleBtn.title = 'Synchronisation / Decalage';
    syncToggleBtn.appendChild(createSvg('M12 4V1L8 5l4 4V6c3.31 0 6 2.69 6 6 0 1.01-.25 1.97-.7 2.8l1.46 1.46A7.93 7.93 0 0 0 20 12c0-4.42-3.58-8-8-8zm0 14c-3.31 0-6-2.69-6-6 0-1.01.25-1.97.7-2.8L5.24 7.74A7.93 7.93 0 0 0 4 12c0 4.42 3.58 8 8 8v3l4-4-4-4v3z', 13));
    const syncLbl = document.createElement('span');
    syncLbl.textContent = 'Sync';
    syncToggleBtn.appendChild(syncLbl);
    actions.appendChild(syncToggleBtn);

    const searchToggleBtn = document.createElement('button');
    searchToggleBtn.className = 'tw-toolbar-btn';
    searchToggleBtn.id = 'tw-search-toggle-btn';
    searchToggleBtn.title = 'Rechercher dans le chat';
    searchToggleBtn.appendChild(createSvg('M15.5 14h-.79l-.28-.27A6.471 6.471 0 0 0 16 9.5 6.5 6.5 0 1 0 9.5 16c1.61 0 3.09-.59 4.23-1.57l.27.28v.79l5 4.99L20.49 19l-4.99-5zm-6 0C7.01 14 5 11.99 5 9.5S7.01 5 9.5 5 14 7.01 14 9.5 11.99 14 9.5 14z', 13));
    actions.appendChild(searchToggleBtn);

    toolbar.appendChild(actions);

    const searchRow = document.createElement('div');
    searchRow.className = 'tw-subbar tw-hidden';
    searchRow.id = 'tw-search-row';

    const searchInput = document.createElement('input');
    searchInput.type = 'text';
    searchInput.id = 'tw-search-input';
    searchInput.placeholder = 'Rechercher dans tout le chat (pseudo ou texte)...';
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
    syncRow.appendChild(offsetInput);

    const nudgePlusBtn = document.createElement('button');
    nudgePlusBtn.className = 'tw-subbar-btn';
    nudgePlusBtn.textContent = '+1s';
    syncRow.appendChild(nudgePlusBtn);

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

    const msgs = document.createElement('div');
    msgs.className = 'tw-messages';

    const empty = document.createElement('div');
    empty.className = 'tw-empty';
    empty.textContent = statusMessage;
    msgs.appendChild(empty);

    const replyTip = document.createElement('div');
    replyTip.className = 'tw-reply-tip tw-hidden';

    panel.appendChild(toolbar);
    panel.appendChild(searchRow);
    panel.appendChild(syncRow);
    panel.appendChild(fallbackNote);
    panel.appendChild(msgs);
    panel.appendChild(replyTip);

    if (!panelAllowed) panel.classList.add('tw-hidden');

    msgs.addEventListener('scroll', hideReplyTip, { passive: true });

    toolbar.addEventListener('click', (e) => {
      if (e.target.closest('.tw-toolbar-actions')) return;
      setCollapsed(!isCollapsed);
    });

    searchToggleBtn.addEventListener('click', () => {
      isSearchOpen = !isSearchOpen;
      searchRow.classList.toggle('tw-hidden', !isSearchOpen);
      searchToggleBtn.classList.toggle('active', isSearchOpen);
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
      exitSearchMode();
    });

    syncToggleBtn.addEventListener('click', () => {
      isSyncOpen = !isSyncOpen;
      syncRow.classList.toggle('tw-hidden', !isSyncOpen);
      syncToggleBtn.classList.toggle('active', isSyncOpen);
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
    return panel;
  }

  function injectPanel() {
    try {
      const point = findInsertionPoint();
      if (!point) return false;

      const panel = buildPanel();
      if (panel.parentElement !== point.parent || (point.before && point.before !== panel && panel.nextSibling !== point.before)) {
        point.parent.insertBefore(panel, point.before);
      }
      panel.classList.toggle('tw-hidden', !panelAllowed);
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
    hideReplyTip();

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
    if (mine === null || !findInsertionPoint()) {
      if (attempts > 0) {
        detectTimer = setTimeout(() => runAutoDetect(videoId, attempts - 1), 400);
      }
      return;
    }

    if (!mine) {
      panelAllowed = false;
      panelEl?.classList.add('tw-hidden');
      return;
    }

    panelAllowed = true;
    injectPanel();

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
      container.scrollTop = container.scrollHeight;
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
      container.scrollTop = container.scrollHeight;
      return;
    }

    if (endIdx > shownIndex) {
      const wasNearBottom = (container.scrollHeight - container.scrollTop - container.clientHeight) < 60;
      const shouldAnimate = (endIdx - shownIndex) <= 6;

      if (container.firstElementChild?.classList.contains('tw-empty')) {
        container.textContent = '';
      }

      const frag = document.createDocumentFragment();
      for (let i = shownIndex; i < endIdx; i++) {
        frag.appendChild(createMessageEl(allMessages[i], i, { animate: shouldAnimate }));
      }
      container.appendChild(frag);
      shownIndex = endIdx;

      while (container.childElementCount > 150) {
        container.removeChild(container.firstElementChild);
      }

      if (wasNearBottom) {
        container.scrollTop = container.scrollHeight;
      }
    }
  }

  function resizePanelToVideo() {
    if (!panelEl || panelEl.classList.contains('tw-hidden') || isCollapsed) return;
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
    }
  }

  function syncTick() {
    if (location.href !== lastHref) {
      handleNavigation();
    }

    if (panelAllowed && (!panelEl || !panelEl.isConnected)) {
      injectPanel();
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
      if (detectTimer) {
        clearTimeout(detectTimer);
        detectTimer = null;
      }
      clearChat();
      panelEl?.classList.add('tw-hidden');
      return;
    }

    const vid = getVideoId();
    if (!vid) return;

    if (vid !== currentVideoId) {
      currentVideoId = vid;
      fetchedForVideoId = null;
      panelAllowed = false;
      if (detectTimer) {
        clearTimeout(detectTimer);
        detectTimer = null;
      }
      clearChat('En attente du chat...');
      panelEl?.classList.add('tw-hidden');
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

  window.addEventListener('resize', () => {
    if (panelAllowed) injectPanel();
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