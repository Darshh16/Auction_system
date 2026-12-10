(() => {
  const root = document.getElementById('auction-console');
  if (!root) return;
  const snapshotUrl = root.dataset.snapshotUrl;
  const actionUrl = root.dataset.actionUrl;
  const publicUrl = root.dataset.displayUrl;
  const socketPath = root.dataset.wsPath;
  const csrf = () => document.querySelector('[name=csrfmiddlewaretoken]')?.value || document.querySelector('meta[name="csrf-token"]')?.content || '';
  let snapshot = null;
  let socket = null;
  let reconnectDelay = 900;
  let reconnectTimer = null;
  let pollTimer = null;
  let toastTimer = null;
  let timerBase = 45;
  let timerAnchor = Date.now();
  let modalAction = null;
  let filterText = '';
  let categoryFilter = '';
  let availablePlayersData = [];
  let availablePage = 1;
  let availableHasNext = false;
  let availableTotal = 0;
  let playerSearchTimer = null;

  const $ = (id) => document.getElementById(id);
  const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
  const fmt = (value) => new Intl.NumberFormat('en-IN', { maximumFractionDigits: 0 }).format(Number(value || 0));
  const money = (value) => `₹${fmt(value)}`;
  const fmtTime = (value) => {
    if (!value) return 'just now';
    try { return new Intl.DateTimeFormat('en-IN', { hour: 'numeric', minute: '2-digit' }).format(new Date(value)); }
    catch { return ''; }
  };
  const statusText = (value) => ({ draft: 'Draft', registration_open: 'Registration open', ready: 'Ready', live: 'Live', paused: 'Paused', completed: 'Completed', archived: 'Archived' }[value] || value || 'Unknown');
  const showToast = (message, kind = 'success') => {
    const el = $('console-toast');
    el.textContent = message;
    el.className = `console-toast toast-${kind}`;
    el.hidden = !message;
    window.clearTimeout(toastTimer);
    if (message) toastTimer = window.setTimeout(() => { el.hidden = true; }, 4600);
  };
  const setConnection = (label, state) => {
    const el = $('console-connection');
    if (!el) return;
    el.className = `connection-pill connection-${state}`;
    el.querySelector('span:last-child').textContent = label;
  };
  const makeKey = () => {
    if (window.crypto?.randomUUID) return window.crypto.randomUUID();
    return `${Date.now()}-${Math.random().toString(16).slice(2)}-${Math.random().toString(16).slice(2)}`;
  };

  async function fetchSnapshot(showConnection = true) {
    try {
      const response = await fetch(snapshotUrl, { credentials: 'same-origin', cache: 'no-store', headers: { 'X-Requested-With': 'XMLHttpRequest' } });
      if (response.status === 401 || response.status === 403) {
        setConnection('Sign-in required', 'offline');
        return;
      }
      if (!response.ok) throw new Error('Could not load the latest auction state.');
      snapshot = await response.json();
      timerBase = Number(snapshot.state?.timer_remaining ?? snapshot.state?.timer_duration ?? 45);
      timerAnchor = Date.now();
      render(snapshot);
      if (showConnection && (!socket || socket.readyState !== WebSocket.OPEN)) setConnection('Synced · fallback refresh', 'fallback');
    } catch (error) {
      if (showConnection) setConnection('Connection issue · retrying', 'offline');
      showToast(error.message, 'error');
    }
  }

  async function sendAction(action, extra = {}) {
    if (!snapshot) return;
    const payload = { action, expected_version: snapshot.version, ...extra };
    const response = await fetch(actionUrl, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf(), 'X-Requested-With': 'XMLHttpRequest' },
      body: JSON.stringify(payload),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      if (response.status === 409) await fetchSnapshot(false);
      throw new Error(data.error || 'This action could not be completed.');
    }
    snapshot = data;
    timerBase = Number(snapshot.state?.timer_remaining ?? snapshot.state?.timer_duration ?? 45);
    timerAnchor = Date.now();
    render(snapshot);
    showToast(data.message || 'Auction state updated.', 'success');
    return data;
  }

  function runAction(action, extra = {}) {
    return sendAction(action, extra).catch((error) => showToast(error.message, 'error'));
  }

  function openModal({ title, description, confirmLabel = 'Confirm', tone = 'primary', eyebrow = 'CONFIRM ACTION', extraHtml = '', onConfirm }) {
    modalAction = onConfirm;
    $('modal-title').textContent = title;
    $('modal-description').textContent = description;
    $('modal-eyebrow').textContent = eyebrow;
    $('modal-confirm').textContent = confirmLabel;
    $('modal-confirm').className = `button button-${tone}`;
    $('modal-extra').innerHTML = extraHtml;
    $('auction-modal').hidden = false;
    document.body.classList.add('modal-open');
    $('modal-confirm').focus();
  }
  function closeModal() {
    $('auction-modal').hidden = true;
    $('modal-extra').innerHTML = '';
    document.body.classList.remove('modal-open');
    modalAction = null;
  }
  $('modal-close').addEventListener('click', closeModal);
  $('modal-cancel').addEventListener('click', closeModal);
  $('auction-modal').addEventListener('click', (event) => { if (event.target === $('auction-modal')) closeModal(); });
  document.addEventListener('keydown', (event) => { if (event.key === 'Escape' && !$('auction-modal').hidden) closeModal(); });
  $('modal-confirm').addEventListener('click', async () => {
    if (!modalAction) return closeModal();
    const callback = modalAction;
    const button = $('modal-confirm');
    button.disabled = true;
    const original = button.textContent;
    button.textContent = 'Saving…';
    try {
      const result = await callback();
      if (result !== false) closeModal();
    } catch (error) {
      showToast(error.message || 'Action could not be completed.', 'error');
    } finally { button.disabled = false; button.textContent = original; }
  });

  function render(snapshotData) {
    const auction = snapshotData.auction;
    const state = snapshotData.state;
    const current = state.current;
    const featured = state.featured;
    $('console-status-pill').className = `status-pill status-${auction.status}`;
    $('console-status-pill').textContent = statusText(auction.status);
    $('console-increment').textContent = fmt(auction.bid_increment);
    $('console-version').textContent = `Sync ${snapshotData.version}`;
    $('current-round-label').textContent = snapshotData.round ? snapshotData.round.name : 'Round not started';

    $('pause-auction-button').hidden = auction.status !== 'live';
    $('resume-auction-button').hidden = auction.status !== 'paused';
    $('new-round-button').hidden = !(auction.status === 'live' && !current && snapshotData.round);
    $('complete-auction-button').hidden = !(['live', 'paused'].includes(auction.status) && !current);
    renderScoreboard(snapshotData.teams || []);
    renderPlayerStage(current, featured, auction, state);
    renderBidControls(snapshotData.teams || [], current, auction);
    availablePlayersData = snapshotData.available_players || [];
    availablePage = 1;
    availableHasNext = Boolean(snapshotData.available_has_more);
    availableTotal = Number(snapshotData.available_total ?? availablePlayersData.length);
    renderQueues(availablePlayersData, snapshotData.unsold_players || [], auction, current);
    if (filterText || categoryFilter) fetchAvailablePlayers(1, false);
    renderActivity(snapshotData.bids || []);
    renderSales(snapshotData.recent_sales || []);
    renderProgress(snapshotData.stats || {});
  }

  function renderScoreboard(teams) {
    const root = $('console-scoreboard');
    if (!teams.length) {
      root.innerHTML = '<div class="console-empty-inline">Add teams in setup to see the purse board.</div>';
      return;
    }
    root.innerHTML = teams.map((team, index) => {
      const ratio = team.initial_purse ? Math.max(0, Math.min(100, (team.remaining_purse / team.initial_purse) * 100)) : 0;
      const low = ratio <= 20;
      return `<article class="score-team-card ${team.is_active ? '' : 'is-inactive'} ${low ? 'is-low-purse' : ''}" style="--team-color:${teamColor(index)}">
        <div class="score-team-top"><span class="score-team-mark">${esc(team.name.slice(0, 1).toUpperCase())}</span><span class="score-team-name">${esc(team.name)}</span>${team.squad_count >= team.squad_limit ? '<span class="team-full-tag">FULL</span>' : ''}</div>
        <strong class="score-purse">${money(team.remaining_purse)}</strong><span class="score-purse-caption">of ${money(team.initial_purse)} left</span>
        <div class="score-team-bottom"><span>${team.squad_count} / ${team.squad_limit} squad</span><span>${money(team.spent)} spent</span></div>
        <div class="score-purse-track"><i style="width:${ratio}%"></i></div>
      </article>`;
    }).join('');
  }
  function teamColor(index) { return ['#6c63ff', '#13a89e', '#ef8a45', '#d75876', '#4187da', '#a05bd4', '#6b9d48', '#c6a03e'][index % 8]; }

  function renderPlayerStage(current, featured, auction, state) {
    const empty = $('player-stage-empty');
    const content = $('player-stage-content');
    const attempt = current || featured;
    if (!attempt) {
      empty.hidden = false;
      content.hidden = true;
      $('current-player-eyebrow').textContent = 'CURRENT PLAYER';
      $('live-lot-indicator').hidden = true;
      return;
    }
    empty.hidden = true;
    content.hidden = false;
    const isCurrent = Boolean(current);
    const player = attempt.player || {};
    $('current-player-eyebrow').textContent = isCurrent ? 'CURRENT PLAYER' : 'LATEST AUCTION RESULT';
    $('live-lot-indicator').hidden = !isCurrent || !['selected', 'bidding'].includes(attempt.status);
    $('player-round-chip').textContent = `ROUND ${attempt.round || 1}`;
    $('stage-player-name').textContent = player.name || 'Player';
    $('stage-player-role').textContent = player.role || 'Player';
    const cat = $('stage-player-category');
    cat.textContent = player.category || 'Unassigned';
    cat.style.setProperty('--category-color', player.category_color || '#94a3b8');
    const photo = $('stage-player-photo');
    const initial = $('stage-player-initial');
    if (player.photo) {
      photo.src = player.photo;
      photo.hidden = false;
      initial.hidden = true;
      photo.onerror = () => { photo.hidden = true; initial.hidden = false; };
    } else {
      photo.hidden = true;
      initial.hidden = false;
    }
    initial.textContent = (player.name || 'P').slice(0, 1).toUpperCase();
    $('stage-player-meta').textContent = [player.age ? `Age ${player.age}` : '', player.society || ''].filter(Boolean).join(' · ');
    const hasBid = attempt.current_bid !== null && attempt.current_bid !== undefined;
    $('price-caption').textContent = hasBid ? 'CURRENT BID' : 'OPENING BID';
    $('current-price').textContent = money(hasBid ? attempt.current_bid : attempt.base_price);
    $('price-subtitle').textContent = hasBid ? 'Highest accepted bid' : 'Base price · first bid starts here';
    $('highest-team-name').textContent = hasBid ? attempt.highest_team : 'No bids yet';
    $('bid-count-label').textContent = hasBid ? `${attempt.bid_count} accepted bid${attempt.bid_count === 1 ? '' : 's'}` : 'Waiting for the first paddle';
    $('next-bid-price').textContent = money(attempt.next_bid);
    const isLive = auction.status === 'live';
    const selected = attempt.status === 'selected';
    const bidding = attempt.status === 'bidding';
    const sold = attempt.status === 'sold';
    const unsold = attempt.status === 'unsold';
    const reversed = attempt.status === 'reversed';
    const cancelled = attempt.status === 'cancelled';
    const resultBanner = $('player-state-banner');
    if (!isCurrent && sold) {
      resultBanner.hidden = false;
      resultBanner.className = 'player-state-banner result-sold';
      resultBanner.innerHTML = `<span>✓</span><strong>SOLD</strong><span>${esc(attempt.winning_team || '')} · ${money(attempt.final_price || 0)}</span>`;
    } else if (!isCurrent && unsold) {
      resultBanner.hidden = false;
      resultBanner.className = 'player-state-banner result-unsold';
      resultBanner.innerHTML = '<span>↶</span><strong>UNSOLD</strong><span>Available for a later round</span>';
    } else if (!isCurrent && reversed) {
      resultBanner.hidden = false;
      resultBanner.className = 'player-state-banner result-reversed';
      resultBanner.innerHTML = '<span>↶</span><strong>SALE REVERSED</strong><span>Returned to the player pool</span>';
    } else if (!isCurrent && cancelled) {
      resultBanner.hidden = false;
      resultBanner.className = 'player-state-banner result-unsold';
      resultBanner.innerHTML = '<span>↶</span><strong>RETURNED</strong><span>Back in the available pool</span>';
    } else {
      resultBanner.hidden = true;
      resultBanner.className = 'player-state-banner';
    }
    $('start-bidding-button').hidden = !(isCurrent && isLive && selected);
    $('sell-player-button').hidden = !(isCurrent && isLive && bidding && hasBid);
    $('mark-unsold-button').hidden = !(isCurrent && isLive && (selected || bidding) && Number(attempt.bid_count) === 0);
    $('return-player-button').hidden = !(isCurrent && isLive && selected && Number(attempt.bid_count) === 0);
    $('undo-bid-button').hidden = !(isCurrent && ['live', 'paused'].includes(auction.status) && bidding && Number(attempt.bid_count) > 0 && !attempt.latest_bid_reversed);
    const latestSale = snapshot?.recent_sales?.[0];
    $('reverse-sale-button').hidden = !(auction.status === 'live' || auction.status === 'paused') || isCurrent || !sold || !latestSale || latestSale.player !== player.name;
    $('timer-start-button').disabled = !isCurrent || !isLive || state.timer_running || Number(state.timer_remaining) <= 0;
    $('timer-pause-button').disabled = !isCurrent || !isLive || !state.timer_running;
    $('timer-reset-button').disabled = !isCurrent || !isLive;
    $('timer-duration-input').value = state.timer_duration || 45;
    $('timer-duration-input').disabled = !isCurrent || !isLive;
    renderTimer(state);
  }

  function renderTimer(state) {
    const isRunning = Boolean(state.timer_running);
    let left = Number(timerBase || 0);
    if (isRunning) left = Math.max(0, left - Math.floor((Date.now() - timerAnchor) / 1000));
    const mins = Math.floor(left / 60).toString().padStart(2, '0');
    const secs = Math.floor(left % 60).toString().padStart(2, '0');
    const value = $('timer-value');
    value.textContent = `${mins}:${secs}`;
    value.classList.toggle('timer-expired', left <= 0);
    value.classList.toggle('timer-running', isRunning);
  }

  function renderBidControls(teams, current, auction) {
    const container = $('team-bid-grid');
    if (!teams.length) { container.innerHTML = '<div class="console-empty-inline">Add teams before starting the auction.</div>'; return; }
    const enabled = Boolean(current && current.status === 'bidding' && auction.status === 'live');
    const next = current?.next_bid || current?.base_price || 0;
    container.innerHTML = teams.map((team, index) => {
      const disabled = !enabled || !team.can_bid;
      const isLeader = current?.highest_team_id === team.id;
      let reason = '';
      if (!team.is_active) reason = 'Inactive';
      else if (isLeader) reason = 'Highest bidder';
      else if (team.squad_count >= team.squad_limit) reason = 'Squad full';
      else if (team.remaining_purse < next) reason = 'Purse too low';
      else if (!enabled) reason = 'Waiting for bidding';
      return `<button class="team-bid-button ${isLeader ? 'is-leading' : ''}" data-bid-team="${esc(team.id)}" ${disabled ? 'disabled' : ''} style="--team-color:${teamColor(index)}">
        <span class="bid-team-top"><span class="bid-team-mark">${esc(team.name.slice(0, 1).toUpperCase())}</span><span class="bid-team-title">${esc(team.name)}</span>${isLeader ? '<span class="leader-tag">LEADS</span>' : ''}</span>
        <span class="bid-team-price">${money(next)} <b>→</b></span>
        <span class="bid-team-foot"><span>${money(team.remaining_purse)} left</span><span>${team.squad_count}/${team.squad_limit} players</span></span>
        ${disabled && !isLeader ? `<span class="bid-disabled-reason">${esc(reason)}</span>` : ''}
      </button>`;
    }).join('');
    container.querySelectorAll('[data-bid-team]').forEach((button) => button.addEventListener('click', async () => {
      if (button.disabled) return;
      button.disabled = true;
      try { await sendAction('bid', { team_id: button.dataset.bidTeam, idempotency_key: makeKey() }); }
      catch (error) { showToast(error.message, 'error'); await fetchSnapshot(false); }
    }));
  }

  async function fetchAvailablePlayers(page = 1, append = false) {
    if (!snapshot) return;
    const url = new URL(root.dataset.playersUrl, window.location.origin);
    url.searchParams.set('page', String(page));
    if (filterText.trim()) url.searchParams.set('q', filterText.trim());
    if (categoryFilter) url.searchParams.set('category', categoryFilter);
    try {
      const response = await fetch(url, { credentials: 'same-origin', cache: 'no-store', headers: { 'X-Requested-With': 'XMLHttpRequest' } });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.error || 'Could not search the player pool.');
      availablePlayersData = append ? [...availablePlayersData, ...(data.players || [])] : (data.players || []);
      availablePage = Number(data.page || 1);
      availableHasNext = Boolean(data.has_next);
      availableTotal = Number(data.total || 0);
      renderQueues(availablePlayersData, snapshot.unsold_players || [], snapshot.auction, snapshot.state.current);
    } catch (error) {
      showToast(error.message, 'error');
    }
  }

  function renderQueues(available, unsold, auction, current) {
    const categories = (snapshot?.categories || []).map((item) => item.name);
    const categorySelect = $('category-filter');
    const selected = categoryFilter;
    categorySelect.innerHTML = '<option value="">All categories</option>' + categories.map((category) => `<option value="${esc(category)}">${esc(category)}</option>`).join('');
    categorySelect.value = selected && categories.includes(selected) ? selected : '';
    categoryFilter = categorySelect.value;
    const filtered = available;
    $('available-count').textContent = fmt(availableTotal || available.length);
    const list = $('available-player-list');
    if (!filtered.length) list.innerHTML = `<div class="queue-empty">${(filterText || categoryFilter) ? 'No players match these filters.' : 'No available players in the pool.'}</div>`;
    else list.innerHTML = filtered.map((player) => `<div class="queue-player-row">
      <span class="queue-player-avatar">${esc(player.name.slice(0, 1).toUpperCase())}</span><span class="queue-player-info"><strong>${esc(player.name)}</strong><small>${esc(player.category)} · ${esc(player.role)}</small></span><span class="queue-player-price">${money(player.base_price)}</span>
      <button class="queue-bring-button" data-bring-lot="${esc(player.id)}" ${auction.status !== 'live' || current ? 'disabled' : ''} title="Bring ${esc(player.name)} to auction">Bring to block <span>→</span></button>
    </div>`).join('');
    list.querySelectorAll('[data-bring-lot]').forEach((button) => button.addEventListener('click', () => {
      const player = available.find((item) => item.id === button.dataset.bringLot);
      if (!player) return;
      openModal({ title: 'Bring player to auction?', description: `${player.name} will be brought forward at a base price of ${money(player.base_price)}.`, confirmLabel: 'Bring to block', eyebrow: 'PLAYER SELECTION', onConfirm: () => runAction('select-player', { lot_id: player.id }) });
    }));
    if (availableHasNext) {
      const remaining = Math.max(0, availableTotal - available.length);
      list.insertAdjacentHTML('beforeend', `<button type="button" class="queue-load-more" id="load-more-players">Load ${Math.min(25, remaining)} more · ${fmt(remaining)} left</button>`);
      $('load-more-players').addEventListener('click', () => fetchAvailablePlayers(availablePage + 1, true));
    }

    $('unsold-count').textContent = fmt(unsold.length);
    const unsoldList = $('unsold-player-list');
    if (!unsold.length) unsoldList.innerHTML = '<div class="queue-empty">No unsold players yet.</div>';
    else unsoldList.innerHTML = unsold.map((player) => { const laterRound = Boolean(snapshot?.round && Number(snapshot.round.number) > Number(player.last_round)); return `<div class="queue-player-row queue-unsold-row"><span class="queue-player-avatar unsold-avatar">↶</span><span class="queue-player-info"><strong>${esc(player.name)}</strong><small>${esc(player.category)} · Last round ${player.last_round || '—'}</small></span><span class="queue-player-price">${money(player.base_price)}</span><button class="queue-bring-button" data-bring-lot="${esc(player.id)}" ${auction.status !== 'live' || current || !laterRound ? 'disabled' : ''} title="${laterRound ? 'Bring unsold player to the block' : 'Start the next round first'}">Re-auction <span>→</span></button></div>`; }).join('');
    unsoldList.querySelectorAll('[data-bring-lot]').forEach((button) => button.addEventListener('click', () => {
      const player = unsold.find((item) => item.id === button.dataset.bringLot);
      if (!player) return;
      openModal({ title: 'Bring unsold player back?', description: `${player.name} will return to the block in ${snapshot.round?.name || 'the current round'} at ${money(player.base_price)}.`, confirmLabel: 'Re-auction player', eyebrow: 'RE-AUCTION', onConfirm: () => runAction('select-player', { lot_id: player.id }) });
    }));
  }

  function renderActivity(bids) {
    const container = $('bid-activity-list');
    const visible = [...bids].reverse().slice(0, 8);
    if (!visible.length) { container.innerHTML = '<div class="empty-activity"><span>↗</span><p>Accepted bids appear here as they happen.</p></div>'; return; }
    container.innerHTML = visible.map((bid, index) => `<div class="activity-row ${bid.reversed ? 'activity-reversed' : ''}"><span class="activity-sequence">${String(bid.sequence).padStart(2, '0')}</span><span class="activity-team-mark" style="--team-color:${teamColor(index)}">${esc(bid.team.slice(0, 1).toUpperCase())}</span><span class="activity-copy"><strong>${esc(bid.team)} ${bid.reversed ? 'bid reversed' : 'raised the paddle'}</strong><small>${fmtTime(bid.created_at)}${bid.reversed ? ' · Reversed' : ''}</small></span><b>${money(bid.amount)}</b></div>`).join('');
  }

  function renderSales(sales) {
    const container = $('recent-sales-list');
    if (!sales.length) { container.innerHTML = '<div class="queue-empty">No confirmed sales yet.</div>'; return; }
    container.innerHTML = sales.slice(0, 5).map((sale) => `<div class="recent-sale-row"><span class="sold-tick">✓</span><span><strong>${esc(sale.player)}</strong><small>${esc(sale.team)} · ${esc(sale.category || '—')}</small></span><b>${money(sale.price)}</b></div>`).join('');
  }

  function renderProgress(stats) {
    const items = [stats.pool || 0, stats.sold || 0, stats.unsold || 0, stats.yet_to_auctioned || 0];
    $('console-progress-stats').innerHTML = `<div><strong>${fmt(items[0])}</strong><span>In pool</span></div><div><strong>${fmt(items[1])}</strong><span>Sold</span></div><div><strong>${fmt(items[2])}</strong><span>Unsold</span></div><div><strong>${fmt(items[3])}</strong><span>To go</span></div>`;
    const done = Number(items[1]) + Number(items[2]);
    const ratio = items[0] ? Math.min(100, Math.round((done / items[0]) * 100)) : 0;
    $('auction-progress-bar').style.width = `${ratio}%`;
    $('progress-caption-left').textContent = `${fmt(done)} of ${fmt(items[0])} players completed`;
    $('progress-caption-right').textContent = `${ratio}%`;
  }

  $('pause-auction-button').addEventListener('click', () => openModal({ title: 'Pause the auction?', description: 'Bids and sale actions will stop. The current player and accepted bids remain saved. The manual timer will stop and keep its remaining time.', confirmLabel: 'Pause auction', tone: 'primary', onConfirm: () => runAction('pause') }));
  $('resume-auction-button').addEventListener('click', () => runAction('resume'));
  $('new-round-button').addEventListener('click', () => openModal({ title: 'Start a new round?', description: 'This closes the current round and opens the next one. Unsold players remain available for you to select manually.', confirmLabel: 'Start next round', eyebrow: 'RE-AUCTION ROUND', onConfirm: () => runAction('new-round') }));
  $('complete-auction-button').addEventListener('click', () => openModal({ title: 'End this auction?', description: 'The auction becomes read-only. You can still view team squads, purse totals and export final reports.', confirmLabel: 'Complete auction', tone: 'danger', eyebrow: 'FINALIZE EVENT', onConfirm: () => runAction('complete') }));
  $('start-bidding-button').addEventListener('click', () => runAction('start-bidding'));
  $('sell-player-button').addEventListener('click', () => {
    const attempt = snapshot?.state?.current;
    if (!attempt) return;
    openModal({ title: 'Confirm this sale', description: `${attempt.player.name} is going to ${attempt.highest_team} for ${money(attempt.current_bid)}. This deducts the amount from the team's purse and adds the player to its squad.`, confirmLabel: `Sell for ${money(attempt.current_bid)}`, eyebrow: 'SALE CONFIRMATION', extraHtml: `<div class="sale-confirm-card"><span>${esc(attempt.player.name)}</span><strong>${esc(attempt.highest_team)}</strong><b>${money(attempt.current_bid)}</b></div>`, onConfirm: () => runAction('sell') });
  });
  $('mark-unsold-button').addEventListener('click', () => {
    const attempt = snapshot?.state?.current;
    if (!attempt) return;
    openModal({ title: 'Mark this player unsold?', description: `${attempt.player.name} will be available to select again in a later round. No team purse will be changed.`, confirmLabel: 'Mark unsold', tone: 'secondary', eyebrow: 'UNSOLD CONFIRMATION', onConfirm: () => runAction('unsold') });
  });
  $('return-player-button').addEventListener('click', () => {
    const attempt = snapshot?.state?.current;
    if (!attempt) return;
    openModal({ title: 'Return player to the pool?', description: `${attempt.player.name} has not received a bid and bidding has not started. They will return to the available player list.`, confirmLabel: 'Return to pool', tone: 'secondary', onConfirm: () => runAction('return-player') });
  });
  $('undo-bid-button').addEventListener('click', () => {
    const attempt = snapshot?.state?.current;
    const latest = [...(snapshot?.bids || [])].reverse().find((bid) => !bid.reversed);
    if (!attempt || !latest) return;
    openModal({ title: 'Undo the last accepted bid?', description: `${latest.team}'s ${money(latest.amount)} bid will be marked reversed in the audit trail. The original record will not be deleted. Enter a reason to continue.`, confirmLabel: 'Record bid correction', tone: 'warning-quiet', eyebrow: 'AUDITED CORRECTION', extraHtml: '<label class="modal-input-label" for="modal-reason">Reason for correction</label><textarea id="modal-reason" class="form-control" rows="3" maxlength="240" placeholder="For example: paddle was recorded for the wrong team"></textarea>', onConfirm: () => {
      const reason = $('modal-reason')?.value.trim() || '';
      if (reason.length < 4) { showToast('Enter a correction reason (at least 4 characters).', 'error'); return false; }
      return runAction('undo-bid', { reason });
    } });
  });
  $('reverse-sale-button').addEventListener('click', () => {
    const sale = snapshot?.recent_sales?.[0];
    if (!sale) return;
    openModal({ title: 'Reverse the last sale?', description: `${sale.player} will return to the pool and ${sale.team}'s purse will be restored by ${money(sale.price)}. This is allowed only while no later player attempt or sale depends on it.`, confirmLabel: 'Reverse sale', tone: 'danger', eyebrow: 'HIGH-IMPACT CORRECTION', extraHtml: '<label class="modal-input-label" for="modal-reason">Reversal reason (required)</label><textarea id="modal-reason" class="form-control" rows="3" maxlength="240" placeholder="Explain why this sale must be reversed"></textarea>', onConfirm: () => {
      const reason = $('modal-reason')?.value.trim() || '';
      if (reason.length < 8) { showToast('Enter a reversal reason (at least 8 characters).', 'error'); return false; }
      return runAction('reverse-sale', { sale_id: sale.id, reason });
    } });
  });
  $('timer-start-button').addEventListener('click', () => runAction('timer-start'));
  $('timer-pause-button').addEventListener('click', () => runAction('timer-pause'));
  $('timer-reset-button').addEventListener('click', () => runAction('timer-reset', { duration_seconds: Number($('timer-duration-input').value || 45) }));
  $('player-search').addEventListener('input', (event) => {
    filterText = event.target.value;
    window.clearTimeout(playerSearchTimer);
    playerSearchTimer = window.setTimeout(() => fetchAvailablePlayers(1, false), 260);
  });
  $('category-filter').addEventListener('change', (event) => {
    categoryFilter = event.target.value;
    fetchAvailablePlayers(1, false);
  });

  $('copy-display-link').addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(publicUrl);
      showToast('Read-only projector link copied. Share it with the venue display.', 'success');
    } catch {
      openModal({ title: 'Projector display link', description: 'Copy this read-only URL and open it on the venue projector.', confirmLabel: 'Done', tone: 'secondary', extraHtml: `<input class="form-control" readonly value="${esc(publicUrl)}" id="display-url-copy">`, onConfirm: async () => { try { await navigator.clipboard.writeText(publicUrl); } catch {} } });
    }
  });

  function connectSocket() {
    window.clearTimeout(reconnectTimer);
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    socket = new WebSocket(`${protocol}//${window.location.host}${socketPath}`);
    socket.onopen = () => {
      reconnectDelay = 900;
      setConnection('Live sync connected', 'online');
      fetchSnapshot(false);
    };
    socket.onmessage = (event) => {
      try {
        const data = JSON.parse(event.data);
        if (data.type === 'auction_state_updated') fetchSnapshot(false);
      } catch { /* Ignore malformed, non-state socket messages. */ }
    };
    socket.onerror = () => setConnection('Reconnecting…', 'offline');
    socket.onclose = () => {
      setConnection('Reconnecting…', 'offline');
      reconnectTimer = window.setTimeout(connectSocket, reconnectDelay);
      reconnectDelay = Math.min(12000, Math.round(reconnectDelay * 1.7));
    };
  }
  document.addEventListener('visibilitychange', () => { if (!document.hidden) fetchSnapshot(false); });
  fetchSnapshot();
  connectSocket();
  pollTimer = window.setInterval(() => {
    if (document.hidden) return;
    if (!socket || socket.readyState !== WebSocket.OPEN) fetchSnapshot(false);
  }, 6000);
  window.setInterval(() => { if (snapshot) renderTimer(snapshot.state); }, 250);
})();
