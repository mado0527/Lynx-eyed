document.querySelector('.saved-report-chart')?.addEventListener('click', event => {
  event.target.closest('.daily-reading')?.focus();
});
