const LIFETIME = 8 * 60 * 1000;
const WORKERS = Math.min(4, navigator.hardwareConcurrency || 2);

let proof = null;
let startedAt = 0;

function findSolution(parameters) {
  const workers = Array.from(
    { length: WORKERS },
    () => new Worker(new URL("solver.js", import.meta.url)),
  );
  return new Promise((resolve, reject) => {
    workers.forEach((worker, start) => {
      worker.onmessage = ({ data }) => resolve(data);
      worker.onerror = reject;
      worker.postMessage({ parameters, start, step: WORKERS });
    });
  }).finally(() => workers.forEach((worker) => worker.terminate()));
}

async function solve() {
  const response = await fetch("challenge");
  if (!response.ok) throw new Error(`Challenge: ${response.status}`);
  const challenge = await response.json();
  const solution = await findSolution(challenge.parameters);
  return btoa(JSON.stringify({ challenge, solution }));
}

export function prepareProof() {
  if (proof && Date.now() - startedAt < LIFETIME) return;
  startedAt = Date.now();
  const current = solve();
  proof = current;
  current.catch(() => {
    if (proof === current) proof = null;
  });
}

export function takeProof() {
  prepareProof();
  const current = proof;
  proof = null;
  return current;
}
