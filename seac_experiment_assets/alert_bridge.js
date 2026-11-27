(function () {
    window.saveSeacAlert = function (alert) {
        return new Promise(function (resolve, reject) {
            const url = new URL('/alert-bridge', location.href);
            url.port = '8061';
            const frame = document.createElement('iframe');
            frame.hidden = true;
            frame.title = 'Save alert';
            const requestId = alert.id;
            let timer;
            function finish(error, result) {
                clearTimeout(timer);
                window.removeEventListener('message', receive);
                frame.remove();
                if (error) reject(new Error(error));
                else resolve(result);
            }
            function receive(event) {
                if (event.source !== frame.contentWindow || event.origin !== url.origin ||
                    !event.data || event.data.type !== 'price-alert-result' ||
                    event.data.requestId !== requestId) return;
                finish(event.data.ok ? null : event.data.error || 'Unable to save alert.', event.data);
            }
            window.addEventListener('message', receive);
            frame.onload = function () {
                frame.contentWindow.postMessage({type: 'price-alert-add', requestId, alert}, url.origin);
            };
            frame.src = url.href;
            timer = setTimeout(function () {
                finish('Could not save: start alerts_dashboard.py on port 8061, then try again.');
            }, 8000);
            document.body.appendChild(frame);
        });
    };
})();
