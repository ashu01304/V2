// Browser storage is a migration source and UI mirror; the server owns alerts.
(function () {
    let imported = false;
    let inFlight;
    async function call(path, body) {
        const response = await fetch(path, body === undefined ? {} : {
            method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || 'Alert backend unavailable.');
        return data;
    }
    function mirror(state) {
        window.alertBackendClient.state = state;
        const current = localStorage.getItem('alerts-saved');
        if (current !== JSON.stringify(state.alerts)) {
            window.dash_clientside.set_props('alerts-saved', {data: state.alerts});
        }
        return state;
    }
    window.alertBackendClient = {
        state: null,
        call,
        async poll() {
            if (inFlight) return inFlight;
            inFlight = (async function () {
                if (!imported) {
                    let clientId = localStorage.getItem('alerts-client-id');
                    if (!clientId) {
                        clientId = crypto.randomUUID();
                        localStorage.setItem('alerts-client-id', clientId);
                    }
                    const legacy = JSON.parse(localStorage.getItem('alerts-saved') || '[]');
                    if (legacy.length && !localStorage.getItem('alerts-before-backend-migration')) {
                        localStorage.setItem('alerts-before-backend-migration', JSON.stringify(legacy));
                    }
                    const previous = JSON.parse(sessionStorage.getItem('alerts-last-quotes') || '{}');
                    await call('/api/alerts/import', {client_id: clientId, alerts: legacy, last_quotes:previous});
                    imported = true;
                }
                return mirror(await call('/api/alerts'));
            })();
            try { return await inFlight; } finally { inFlight = null; }
        }
    };
})();
