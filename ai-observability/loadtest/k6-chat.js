// k6 load test for /chat: 10, 25 and 50 requests/s for 5 minutes each.
//   k6 run -e URL=http://localhost:8000 k6-chat.js
// Or without installing k6:
//   docker run --rm -i --network host grafana/k6 run - <k6-chat.js
import http from 'k6/http';
import { check } from 'k6';
import { Counter } from 'k6/metrics';

const URL = __ENV.URL || 'http://localhost:8000';
const STAGE = __ENV.STAGE_DURATION || '5m';
const outcomes = new Counter('chat_outcomes');

const QUESTIONS = [
  'What are your opening hours?',
  'How do I book an appointment?',
  'How much is a private GP consultation?',
  'Do you accept Bupa insurance?',
  'How do I get a repeat prescription?',
  'Is there parking at the clinic?',
];

function level(rate, startTime) {
  return {
    executor: 'constant-arrival-rate',
    rate, timeUnit: '1s', duration: STAGE, startTime,
    preAllocatedVUs: rate * 4, maxVUs: rate * 20,
    tags: { level: `${rate}rps` },
  };
}

export const options = {
  scenarios: {
    rps10: level(10, '0s'),
    rps25: level(25, STAGE),
    rps50: level(50, `${2 * parseInt(STAGE)}m`),
  },
  thresholds: {
    'http_req_failed': ['rate<0.01'],
    'http_req_duration{level:10rps}': ['p(95)<3000'],
    'http_req_duration{level:25rps}': ['p(95)<3000'],
    'http_req_duration{level:50rps}': ['p(95)<3000'],
  },
  summaryTrendStats: ['p(50)', 'p(95)', 'p(99)', 'max'],
};

export default function () {
  const q = QUESTIONS[Math.floor(Math.random() * QUESTIONS.length)];
  const res = http.post(`${URL}/chat`, JSON.stringify({ message: q }), {
    headers: { 'Content-Type': 'application/json' }, timeout: '30s',
  });
  check(res, { 'status 200': (r) => r.status === 200 });
  if (res.status === 200) outcomes.add(1, { outcome: res.json('outcome') });
}
