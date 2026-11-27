// Keep browser-local alerts on the same hostname when crossing dashboard ports.
document.addEventListener('click', function (event) {
    const link = event.target instanceof Element && event.target.closest('a[data-dashboard-port]');
    if (!link) return;
    const url = new URL(link.href);
    url.hostname = window.location.hostname;
    url.port = link.dataset.dashboardPort;
    link.href = url.href;
}, true);
