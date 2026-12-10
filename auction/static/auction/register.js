(() => {
  const root = document.getElementById('registration-app');
  if (!root || root.dataset.open !== 'true') return;
  const alertBox = document.getElementById('registration-alert');
  const mobileInput = document.getElementById('mobile-input');
  const otpInput = document.getElementById('otp-input');
  const phoneStep = document.getElementById('phone-step');
  const otpStep = document.getElementById('otp-step');
  const profileStep = document.getElementById('profile-step');
  const success = document.getElementById('registration-success');
  const devNote = document.getElementById('otp-dev-note');
  let verifiedMobile = '';

  const csrf = () => document.querySelector('[name=csrfmiddlewaretoken]')?.value || document.querySelector('meta[name="csrf-token"]')?.content || '';
  const showAlert = (message, kind = 'error') => {
    alertBox.textContent = message;
    alertBox.className = `registration-alert alert-${kind}`;
    alertBox.hidden = !message;
    if (message) alertBox.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  };
  const setBusy = (button, busy, busyText = 'Please wait…') => {
    if (!button) return;
    if (busy) {
      button.dataset.originalText = button.innerHTML;
      button.disabled = true;
      button.innerHTML = `<span class="button-spinner"></span>${busyText}`;
    } else {
      button.disabled = false;
      if (button.dataset.originalText) button.innerHTML = button.dataset.originalText;
    }
  };
  const sendJson = async (url, body) => {
    const response = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf(), 'X-Requested-With': 'XMLHttpRequest' }, body: JSON.stringify(body), credentials: 'same-origin' });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) throw new Error(data.error || 'Something went wrong. Please try again.');
    return data;
  };
  const changeStep = (step) => {
    phoneStep.hidden = step !== 1;
    otpStep.hidden = step !== 2;
    profileStep.hidden = step !== 3;
    success.hidden = step !== 4;
    const titles = { 1: ['Verify your mobile', 'We’ll send a one-time code to confirm this number belongs to you.'], 2: ['Enter your code', 'Confirm the six-digit code sent to your mobile.'], 3: ['Your cricket profile', 'A few details help the organizer prepare a fair auction.'] };
    if (titles[step]) {
      document.getElementById('registration-step-title').textContent = titles[step][0];
      document.getElementById('registration-step-subtitle').textContent = titles[step][1];
    }
    document.querySelectorAll('[data-step-indicator]').forEach((el) => {
      const n = Number(el.dataset.stepIndicator);
      el.classList.toggle('is-current', n === step);
      el.classList.toggle('is-done', n < step || step === 4);
    });
    if (step === 2) otpInput.focus();
    if (step === 3) document.getElementById('profile-name').focus();
  };

  async function requestCode(button = document.getElementById('request-otp-button')) {
    showAlert('');
    devNote.hidden = true;
    const mobile = mobileInput.value.trim();
    if (!mobile) { showAlert('Enter your mobile number first.'); mobileInput.focus(); return; }
    setBusy(button, true, 'Sending code…');
    try {
      const data = await sendJson(root.dataset.requestUrl, { mobile });
      verifiedMobile = mobile;
      document.getElementById('masked-mobile').textContent = data.masked_mobile;
      document.getElementById('verified-mobile-label').textContent = `${data.masked_mobile} · verified`;
      if (data.dev_mode && data.dev_code) {
        devNote.innerHTML = `<strong>Local development code:</strong> <code>${data.dev_code}</code><span>This code is shown only in DEBUG console mode.</span>`;
        devNote.hidden = false;
      }
      otpInput.value = '';
      changeStep(2);
      showAlert(data.message, 'success');
    } catch (error) {
      showAlert(error.message);
    } finally {
      setBusy(button, false);
    }
  }

  document.getElementById('request-otp-button')?.addEventListener('click', (event) => requestCode(event.currentTarget));
  document.getElementById('resend-otp-button')?.addEventListener('click', (event) => requestCode(event.currentTarget));
  document.getElementById('change-mobile-button')?.addEventListener('click', () => {
    showAlert('');
    devNote.hidden = true;
    changeStep(1);
  });
  document.getElementById('verify-otp-button')?.addEventListener('click', async (event) => {
    showAlert('');
    const button = event.currentTarget;
    setBusy(button, true, 'Checking code…');
    try {
      const data = await sendJson(root.dataset.verifyUrl, { mobile: verifiedMobile, code: otpInput.value.trim() });
      document.getElementById('verified-mobile-label').textContent = `${data.masked_mobile} · verified`;
      showAlert(data.message, 'success');
      changeStep(3);
    } catch (error) {
      showAlert(error.message);
      otpInput.focus();
    } finally {
      setBusy(button, false);
    }
  });
  otpInput?.addEventListener('input', () => { otpInput.value = otpInput.value.replace(/\D/g, '').slice(0, 6); });
  otpInput?.addEventListener('keydown', (event) => { if (event.key === 'Enter') document.getElementById('verify-otp-button').click(); });

  document.getElementById('registration-profile-form')?.addEventListener('submit', async (event) => {
    event.preventDefault();
    showAlert('');
    const form = event.currentTarget;
    const button = document.getElementById('submit-profile-button');
    form.querySelectorAll('.field-error').forEach((el) => el.remove());
    form.querySelectorAll('.has-error').forEach((el) => el.classList.remove('has-error'));
    setBusy(button, true, 'Submitting profile…');
    try {
      const response = await fetch(root.dataset.submitUrl, { method: 'POST', headers: { 'X-CSRFToken': csrf(), 'X-Requested-With': 'XMLHttpRequest' }, body: new FormData(form), credentials: 'same-origin' });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.ok) {
        if (data.errors) {
          Object.entries(data.errors).forEach(([name, messages]) => {
            const input = form.querySelector(`[name="${CSS.escape(name)}"]`);
            const field = input?.closest('.form-field');
            if (field) {
              field.classList.add('has-error');
              const error = document.createElement('p');
              error.className = 'field-error';
              error.textContent = messages.join(' ');
              field.appendChild(error);
            }
          });
        }
        throw new Error(data.error || 'Please check your details.');
      }
      document.getElementById('success-player-name').textContent = data.player_name;
      showAlert('');
      changeStep(4);
    } catch (error) {
      showAlert(error.message);
    } finally {
      setBusy(button, false);
    }
  });
})();
