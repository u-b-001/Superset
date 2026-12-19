// Test driver: runs an n8n Code-node body with minimal $, $input shims. Usage: node run_node.js <file.js> <scenario.json>
const fs = require('fs');
const [file, scenarioPath] = process.argv.slice(2);
const sc = JSON.parse(fs.readFileSync(scenarioPath, 'utf8'));
const nodes = sc.nodes || {};
const $ = name => ({ first: () => ({ json: nodes[name] }), all: () => [{ json: nodes[name] }] });
const input = sc.input || [];
const $input = { first: () => input[0], all: () => input };
const fn = new Function('$', '$input', fs.readFileSync(file, 'utf8'));
process.stdout.write(JSON.stringify(fn($, $input)));
