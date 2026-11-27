// A save from 8057 updates any already-open alert dashboard on this origin.
window.addEventListener('storage', function (event) {
    if (event.key !== 'alerts-saved' || !window.dash_clientside) return;
    try {
        if (window.alertBackendClient) window.alertBackendClient.poll().then(function (state) {
            window.dash_clientside.set_props('alerts-backend-state', {data: state});
        }).catch(function () {});
    } catch (_) { /* Leave existing alerts intact if browser storage is unreadable. */ }
});
