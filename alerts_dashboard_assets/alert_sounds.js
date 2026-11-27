// This button changes the server setting. Alarm decisions and playback run there.
document.addEventListener('click', async function (event) {
    const button = event.target instanceof Element && event.target.closest('#alerts-sound');
    if (!button || button.disabled) return;
    const client = window.alertBackendClient;
    if (!client || !client.state) return;
    button.disabled = true;
    try {
        const enabled = !client.state.sound_enabled;
        await client.call('/api/alerts/sound', {enabled});
        const state = await client.poll();
        window.dash_clientside.set_props('alerts-backend-state', {data: state});
        if (enabled) await client.call('/alert-sound', {bells: 1});
    } catch (error) {
        window.dash_clientside.set_props('alerts-feed-status', {children: error.message});
    } finally {
        button.disabled = false;
    }
});
