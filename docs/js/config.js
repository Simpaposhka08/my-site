
/* Set the backend URL depending on where the frontend is running.
   Local development uses localhost.
   Published site uses CloudPub HTTPS URL.
   Never put database credentials here. */

var localHost =
    window.location.hostname === 'localhost' ||
    window.location.hostname === '127.0.0.1';

window.QUALITY_API_URL =
    window.QUALITY_API_URL ||
    (
        localHost
            ? 'http://127.0.0.1:8000/api'
            : 'https://meanly-spruce-meerkat.cloudpub.ru/api'
    );
