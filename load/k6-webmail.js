import http from 'k6/http';
import exec from 'k6/execution';
import { check, sleep } from 'k6';

const BASE = __ENV.BASE_URL || 'http://webmail:5000';

export const options = {
  noCookiesReset: true,            // keep each virtual user logged in across iterations
  stages: [
    { duration: '30s', target: 10 },
    { duration: '1m', target: 30 },
    { duration: '1m', target: 30 },
    { duration: '30s', target: 0 },
  ],
  thresholds: {                    // performance gate: the job fails if these are not met
    http_req_failed: ['rate<0.01'],
    http_req_duration: ['p(95)<500'],
  },
};

export default function () {
  if (exec.vu.iterationInScenario === 0) {
    const r = http.post(`${BASE}/login`, { email: 'alice@lab.local', password: __ENV.SEED_PASSWORD });
    check(r, { 'logged in': (res) => res.status === 200 && res.url.endsWith('/inbox') });
  }
  check(http.get(`${BASE}/inbox`), { 'inbox 200': (r) => r.status === 200 });
  check(http.get(`${BASE}/inbox?q=load`), { 'search 200': (r) => r.status === 200 });
  check(http.post(`${BASE}/compose`, { to: 'bob@lab.local', subject: `load ${exec.vu.idInTest}`, body: 'k6' }),
        { 'send 200': (r) => r.status === 200 });
  sleep(1);
}
