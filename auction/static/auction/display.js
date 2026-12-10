(() => {
  const root = document.getElementById('public-display');
  if (!root) return;
  const snapshotUrl = root.dataset.snapshotUrl;
  const socketPath = root.dataset.wsPath;
  let socket = null;
  let reconnectDelay = 1000;
  let reconnectTimer = null;
  let snapshot = null;
  let timerBase = 45;
  let timerAnchor = Date.now();

  const $ = (id) => document.getElementById(id);
  const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
  const fmt = (value) => new Intl.NumberFormat('en-IN', { maximumFractionDigits: 0 }).format(Number(value || 0));
  const money = (value) => `₹${fmt(value)}`;
  const colors = ['#6c63ff', '#13a89e', '#ef8a45', '#d75876', '#4187da', '#a05bd4', '#6b9d48', '#c6a03e'];
  const statusLabel = (status) => ({ draft: 'DRAFT', registration_open: 'REGISTRATION OPEN', ready: 'READY', live: 'LIVE AUCTION', paused: 'PAUSED', completed: 'AUCTION COMPLETE', archived: 'ARCHIVED' }[status] || String(status || 'WAITING').toUpperCase());
  const timeFmt = (value) => {
    if (!value) return '';
    try { return new Intl.DateTimeFormat('en-IN', { hour: 'numeric', minute: '2-digit' }).format(new Date(value)); } catch { return ''; }
  };
  function setConnection(label, state) {
    const el = $('display-connection');
    el.innerHTML = `<i></i>${esc(label)}`;
    el.className = `projector-connection projector-connection-${state}`;
  }

  async function loadSnapshot() {
    try {
      const response = await fetch(snapshotUrl, { cache: 'no-store', credentials: 'same-origin' });
      if (!response.ok) throw new Error('Display link is unavailable.');
      snapshot = await response.json();
      timerBase = Number(snapshot.state?.timer_remaining ?? snapshot.state?.timer_duration ?? 45);
      timerAnchor = Date.now();
      render(snapshot);
      if (!socket || socket.readyState !== WebSocket.OPEN) setConnection('Reconnecting to live data', 'warning');
    } catch (error) {
      setConnection(error.message, 'offline');
    }
  }

  function render(data) {
    const auction = data.auction || {};
    const state = data.state || {};
    const current = state.current;
    const attempt = current || state.featured;
    const isCurrent = Boolean(current);
    const stats = data.stats || {};
    const status = $('display-status');
    status.className = `projector-live-state display-status-${auction.status}`;
    status.innerHTML = `<i></i><span>${esc(statusLabel(auction.status))}</span>`;
    $('display-round').textContent = data.round ? String(data.round.name).toUpperCase() : 'ROUND —';
    renderScoreboard(data.teams || []);
    renderStage(attempt, isCurrent, auction, state);
    renderStats(stats);
    renderSales(data.recent_sales || [], stats);
    renderSquads(data.teams || [], data.recent_sales || []);
    $('display-updated-at').textContent = `Updated ${new Intl.DateTimeFormat('en-IN', { hour: '2-digit', minute: '2-digit', second: '2-digit' }).format(new Date())}`;
  }

  function renderScoreboard(teams) {
    const container = $('display-scoreboard');
    if (!teams.length) { container.innerHTML = '<div class="projector-loading">No teams have been added yet.</div>'; return; }
    container.innerHTML = teams.map((team, index) => {
      const ratio = team.initial_purse ? Math.max(0, Math.min(100, (team.remaining_purse / team.initial_purse) * 100)) : 0;
      const color = colors[index % colors.length];
      return `<article class="projector-team-score" style="--team-color:${color}"><div class="projector-team-score-top"><span class="projector-team-monogram">${esc(team.name.slice(0, 1).toUpperCase())}</span><strong>${esc(team.name)}</strong><span class="projector-score-squad">${fmt(team.squad_count)} / ${fmt(team.squad_limit)}</span></div><strong class="projector-purse-amount">${money(team.remaining_purse)}</strong><div class="projector-purse-meta"><span>remaining</span><span>${money(team.spent)} spent</span></div><div class="projector-purse-track"><i style="width:${ratio}%"></i></div></article>`;
    }).join('');
  }

  function renderStage(attempt, isCurrent, auction, state) {
    const empty = $('display-empty');
    const content = $('display-current-content');
    if (!attempt) {
      empty.hidden = false;
      content.hidden = true;
      $('display-stage-eyebrow').textContent = 'CURRENT PLAYER';
      $('display-stage-badge').textContent = auction.status === 'live' ? 'READY' : statusLabel(auction.status);
      $('display-stage-badge').className = 'projector-stage-badge';
      return;
    }
    empty.hidden = true;
    content.hidden = false;
    const player = attempt.player || {};
    const badge = $('display-stage-badge');
    const stat = attempt.status;
    $('display-stage-eyebrow').textContent = isCurrent ? 'ON THE BLOCK' : 'LATEST RESULT';
    let badgeText = isCurrent ? (stat === 'bidding' ? 'BIDDING OPEN' : 'PLAYER SELECTED') : stat.toUpperCase();
    if (stat === 'reversed') badgeText = 'SALE REVERSED';
    badge.textContent = badgeText;
    badge.className = `projector-stage-badge stage-badge-${stat}`;
    $('display-player-name').textContent = player.name || 'Player';
    $('display-player-category').textContent = player.category || 'Unassigned';
    $('display-player-category').style.setProperty('--category-color', player.category_color || '#94a3b8');
    $('display-player-role').textContent = player.role || 'Player';
    $('display-player-extra').textContent = [player.age ? `AGE ${player.age}` : '', player.society || ''].filter(Boolean).join(' · ');
    const photo = $('display-player-photo');
    const initial = $('display-player-initial');
    if (player.photo) {
      photo.src = player.photo;
      photo.hidden = false;
      initial.hidden = true;
      photo.onerror = () => { photo.hidden = true; initial.hidden = false; };
    } else { photo.hidden = true; initial.hidden = false; }
    initial.textContent = (player.name || 'P').slice(0, 1).toUpperCase();
    const hasBid = attempt.current_bid !== null && attempt.current_bid !== undefined;
    $('display-price-caption').textContent = hasBid ? 'CURRENT BID' : 'OPENING BID';
    $('display-current-price').textContent = money(hasBid ? attempt.current_bid : attempt.base_price);
    $('display-price-subtitle').textContent = hasBid ? 'Highest accepted bid' : 'Base price · first bid';
    $('display-highest-team').textContent = hasBid ? (attempt.highest_team || 'No team') : 'Awaiting first bid';
    $('display-bid-count').textContent = hasBid ? `${fmt(attempt.bid_count)} accepted bid${attempt.bid_count === 1 ? '' : 's'}` : 'First bid at base price';
    $('display-next-bid').textContent = money(attempt.next_bid);
    const result = $('display-result');
    if (!isCurrent && stat === 'sold') {
      result.hidden = false;
      result.className = 'projector-result-banner projector-result-sold';
      result.innerHTML = `<span>✓</span><strong>SOLD</strong><span>${esc(attempt.winning_team || '')} · ${money(attempt.final_price || 0)}</span>`;
    } else if (!isCurrent && stat === 'unsold') {
      result.hidden = false;
      result.className = 'projector-result-banner projector-result-unsold';
      result.innerHTML = '<span>↶</span><strong>UNSOLD</strong><span>Available in a later round</span>';
    } else if (!isCurrent && stat === 'reversed') {
      result.hidden = false;
      result.className = 'projector-result-banner projector-result-reversed';
      result.innerHTML = '<span>↶</span><strong>SALE REVERSED</strong><span>Player returned to the pool</span>';
    } else { result.hidden = true; }
    const timerBox = $('display-timer-box');
    timerBox.hidden = !isCurrent;
    renderTimer(state);
  }

  function renderTimer(state) {
    const box = $('display-timer-box');
    if (box.hidden) return;
    const running = Boolean(state.timer_running);
    let left = Number(timerBase || 0);
    if (running) left = Math.max(0, left - Math.floor((Date.now() - timerAnchor) / 1000));
    $('display-timer').textContent = `${Math.floor(left / 60).toString().padStart(2, '0')}:${Math.floor(left % 60).toString().padStart(2, '0')}`;
    $('display-timer').classList.toggle('is-expired', left <= 0);
    $('display-timer-label').textContent = left <= 0 ? 'TIME EXPIRED · MASTER CONTROLS' : running ? 'TIMER RUNNING' : 'TIMER STOPPED';
  }

  function renderStats(stats) {
    const pool = Number(stats.pool || 0);
    const sold = Number(stats.sold || 0);
    const unsold = Number(stats.unsold || 0);
    const toGo = Number(stats.yet_to_auctioned || 0);
    const done = sold + unsold;
    const ratio = pool ? Math.min(100, Math.round((done / pool) * 100)) : 0;
    $('display-stats-grid').innerHTML = `<div><strong>${fmt(pool)}</strong><span>Players in pool</span></div><div><strong>${fmt(sold)}</strong><span>Sold</span></div><div><strong>${fmt(unsold)}</strong><span>Unsold</span></div><div><strong>${fmt(toGo)}</strong><span>To go</span></div>`;
    $('display-progress-percent').textContent = `${ratio}%`;
    $('display-progress-bar').style.width = `${ratio}%`;
    $('display-sale-count').textContent = `${fmt(sold)} SOLD`;
  }

  function renderSales(sales, stats) {
    const container = $('display-recent-sales');
    if (!sales.length) { container.innerHTML = '<div class="projector-no-sales">Confirmed sales will appear here.</div>'; return; }
    container.innerHTML = sales.slice(0, 4).map((sale, index) => `<div class="projector-sale-row"><span class="projector-sale-index">${String(index + 1).padStart(2, '0')}</span><span class="projector-sale-player"><strong>${esc(sale.player)}</strong><small>${esc(sale.team)} · ${esc(sale.category || '—')}</small></span><strong class="projector-sale-price">${money(sale.price)}</strong></div>`).join('');
  }

  function renderSquads(teams, sales) {
    const container = $('display-team-squads');
    if (!teams.length) { container.innerHTML = '<div class="projector-loading">Team squads will appear here.</div>'; return; }
    container.innerHTML = teams.map((team, index) => {
      const teamSales = sales.filter((sale) => sale.team_id === team.id).slice(0, 2);
      const color = colors[index % colors.length];
      return `<article class="projector-squad-card" style="--team-color:${color}"><div class="projector-squad-head"><span class="projector-squad-mark">${esc(team.name.slice(0, 1).toUpperCase())}</span><div><strong>${esc(team.name)}</strong><small>${fmt(team.squad_count)} player${team.squad_count === 1 ? '' : 's'} · ${fmt(team.squad_limit)} max</small></div><span class="projector-squad-count">${fmt(team.squad_count)}</span></div><div class="projector-squad-purse-line"><span>Remaining purse</span><strong>${money(team.remaining_purse)}</strong></div><div class="projector-squad-mini-roster">${teamSales.length ? teamSales.map((sale) => `<div><span>${esc(sale.player)}</span><b>${money(sale.price)}</b></div>`).join('') : '<span class="projector-roster-empty">No players bought yet</span>'}</div></article>`;
    }).join('');
  }

  $('fullscreen-button').addEventListener('click', async () => {
    try {
      if (!document.fullscreenElement) await document.documentElement.requestFullscreen();
      else await document.exitFullscreen();
    } catch { setConnection('Use browser full-screen mode', 'warning'); }
  });

  function connect() {
    window.clearTimeout(reconnectTimer);
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    socket = new WebSocket(`${protocol}//${window.location.host}${socketPath}`);
    socket.onopen = () => { reconnectDelay = 1000; setConnection('Live sync connected', 'online'); loadSnapshot(); };
    socket.onmessage = (event) => {
      try { const data = JSON.parse(event.data); if (data.type === 'auction_state_updated') loadSnapshot(); }
      catch { /* ignore */ }
    };
    socket.onerror = () => setConnection('Reconnecting…', 'warning');
    socket.onclose = () => {
      setConnection('Reconnecting…', 'warning');
      reconnectTimer = window.setTimeout(connect, reconnectDelay);
      reconnectDelay = Math.min(15000, Math.round(reconnectDelay * 1.7));
    };
  }
  document.addEventListener('visibilitychange', () => { if (!document.hidden) loadSnapshot(); });
  loadSnapshot();
  connect();
  window.setInterval(() => { if (document.hidden) return; if (!socket || socket.readyState !== WebSocket.OPEN) loadSnapshot(); }, 6000);
  window.setInterval(() => { if (snapshot) renderTimer(snapshot.state || {}); }, 250);
})();
