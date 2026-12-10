(() => {
  const csrf = () => document.querySelector('.csrf-storage [name=csrfmiddlewaretoken]')?.value || document.querySelector('[name=csrfmiddlewaretoken]')?.value || '';
  const toast = (message, kind = 'success') => {
    let host = document.querySelector('.global-toast-host');
    if (!host) {
      host = document.createElement('div');
      host.className = 'global-toast-host';
      document.body.appendChild(host);
    }
    const item = document.createElement('div');
    item.className = `global-toast global-toast-${kind}`;
    item.textContent = message;
    host.appendChild(item);
    window.setTimeout(() => item.remove(), 4200);
  };

  document.getElementById('mobile-menu-button')?.addEventListener('click', () => {
    document.getElementById('sidebar')?.classList.toggle('sidebar-open');
  });
  document.querySelectorAll('.flash-close').forEach((button) => button.addEventListener('click', () => button.closest('.flash-message')?.remove()));

  document.addEventListener('click', async (event) => {
    const copyButton = event.target.closest('[data-copy-target]');
    if (copyButton) {
      const target = document.getElementById(copyButton.dataset.copyTarget);
      if (target) {
        try {
          await navigator.clipboard.writeText(target.value || target.textContent || '');
          toast('Link copied to clipboard.');
        } catch {
          target.focus(); target.select();
          try { document.execCommand('copy'); toast('Link copied to clipboard.'); }
          catch { toast('Select and copy the link manually.', 'warning'); }
        }
      }
    }

    const actionButton = event.target.closest('[data-auction-action]');
    if (actionButton) {
      event.preventDefault();
      const question = actionButton.dataset.actionConfirm;
      if (question && !window.confirm(question)) return;
      actionButton.disabled = true;
      const original = actionButton.innerHTML;
      actionButton.innerHTML = '<span class="button-spinner"></span> Saving…';
      try {
        const response = await fetch(actionButton.dataset.actionUrl, {
          method: 'POST', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf(), 'X-Requested-With': 'XMLHttpRequest' },
          body: JSON.stringify({ action: actionButton.dataset.auctionAction }),
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok || !data.ok) throw new Error(data.error || 'The action could not be completed.');
        toast(data.message || 'Auction settings updated.');
        window.setTimeout(() => window.location.reload(), 450);
      } catch (error) {
        toast(error.message, 'error');
        actionButton.disabled = false;
        actionButton.innerHTML = original;
      }
      return;
    }

    const confirmButton = event.target.closest('[data-confirm]');
    if (confirmButton && !confirmButton.dataset.confirmed) {
      if (!window.confirm(confirmButton.dataset.confirm)) event.preventDefault();
      else confirmButton.dataset.confirmed = 'true';
    }
  });

  document.querySelectorAll('form[data-confirm-form]').forEach((form) => {
    form.addEventListener('submit', (event) => {
      if (!window.confirm(form.dataset.confirmForm)) event.preventDefault();
    });
  });
})();
