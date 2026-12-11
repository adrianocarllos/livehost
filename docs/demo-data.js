/*
 * Fake data for the README screenshot. Nothing here comes from a real server.
 * Injected before the page script; it replaces EventSource('stream') and fetch('ping').
 *
 * Regenerate docs/screenshot.png (from the repository root, with Chrome or Edge):
 *   sed 's|<head>|<head><script src="../../docs/demo-data.js"></script>|' livehost/web/index.html > livehost/web/demo.html
 *   chrome --headless=new --lang=en-US --window-size=1280,1200 --force-device-scale-factor=2 \
 *          --virtual-time-budget=8000 --hide-scrollbars --screenshot=docs/screenshot.png livehost/web/demo.html
 *   rm livehost/web/demo.html
 */
(function () {
    'use strict';
    let tick = 0;
    const wobble = (base, amp) => Math.max(0, base + Math.sin(tick * 1.7 + base) * amp);

    const APPS = [
        ['orders-api', 'Spring Boot · REST API', 'java', 812, 3.4, 1],
        ['postgresql@16-main', 'PostgreSQL Cluster 16-main', 'db', 486, 1.8, 11],
        ['storefront', 'Next.js storefront', 'node', 214, 0.9, 1],
        ['System', '', 'sys', 176, 0.3, 21],
        ['worker', 'Celery background jobs', 'python', 142, 6.1, 4],
        ['redis-server', 'Advanced key-value store', 'db', 96, 0.4, 1],
        ['grafana', 'container · grafana/grafana:11', 'container', 88, 0.2, 1],
        ['Docker', 'dockerd + containerd', 'infra', 74, 0.1, 2],
        ['nginx', 'A high performance web server and a reverse proxy server', 'web', 18, 0.2, 5],
        ['livehost', 'LiveHost real-time server monitor', 'python', 12, 0.4, 1],
        ['User sessions', '', 'user', 6, 0.0, 2],
    ];

    function snapshot() {
        tick++;
        return {
            t: Date.now(), title: 'demo-server', version: '1.2.0',
            cpu: wobble(14.2, 1.5), ncpu: 4, load: [0.58, 0.51, 0.47],
            mem_total_mb: 7941, mem_used_mb: Math.round(wobble(3180, 15)),
            disk_total_mb: 163840, disk_used_mb: 61850, disk_avail_mb: 93600,
            disks: [{ path: '/', total_mb: 40960, used_mb: 16000, avail_mb: 22900 }, { path: '/var', total_mb: 122880, used_mb: 45850, avail_mb: 70700 }],
            iface: 'eth0', rx_mbps: wobble(2.4, 0.3), tx_mbps: wobble(0.7, 0.1),
            uptime_s: 12 * 86400 + 4 * 3600,
            apps: APPS.map(([name, desc, kind, mem, cpu, procs]) => ({
                name, desc, kind, mem_mb: wobble(mem, mem * 0.004), cpu: wobble(cpu, cpu * 0.1), procs,
            })),
        };
    }

    window.EventSource = class {
        constructor() {
            setTimeout(() => {
                this.onopen && this.onopen();
                const send = () => this.onmessage && this.onmessage({ data: JSON.stringify(snapshot()) });
                send();
                setInterval(send, 1000);
            }, 30);
        }
        close() {}
    };

    // headless screenshots run on virtual time, where animation frames barely fire: drive them by timer
    window.requestAnimationFrame = cb => setTimeout(() => cb(performance.now()), 16);

    window.fetch = () => new Promise(resolve => setTimeout(() => resolve(new Response(null, { status: 204 })), 28));
})();
