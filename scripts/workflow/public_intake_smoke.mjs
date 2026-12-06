import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { writeFile } from 'node:fs/promises';

const fixtureDigest = 'bf0e436f560c96c536dfc059eeaa17f297d420820e71f6f3ae03a8fe5be5280a';
const fixtureByteCount = 1923;
const example = Buffer.from('UEsDBBQAAAAAAAAAIVxvYassFAAAABQAAAAIAAAAbWltZXR5cGVhcHBsaWNhdGlvbi9lcHViK3ppcFBLAwQUAAAAAAAAACFcd1crk+oAAADqAAAAFgAAAE1FVEEtSU5GL2NvbnRhaW5lci54bWw8P3htbCB2ZXJzaW9uPSIxLjAiIGVuY29kaW5nPSJVVEYtOCI/Pjxjb250YWluZXIgdmVyc2lvbj0iMS4wIiB4bWxucz0idXJuOm9hc2lzOm5hbWVzOnRjOm9wZW5kb2N1bWVudDp4bWxuczpjb250YWluZXIiPjxyb290ZmlsZXM+PHJvb3RmaWxlIGZ1bGwtcGF0aD0iRVBVQi9ib29rLm9wZiIgbWVkaWEtdHlwZT0iYXBwbGljYXRpb24vb2VicHMtcGFja2FnZSt4bWwiLz48L3Jvb3RmaWxlcz48L2NvbnRhaW5lcj5QSwMEFAAAAAAAAAAhXDBVnj6NAgAAjQIAAA0AAABFUFVCL2Jvb2sub3BmPD94bWwgdmVyc2lvbj0iMS4wIiBlbmNvZGluZz0iVVRGLTgiPz48cGFja2FnZSB4bWxucz0iaHR0cDovL3d3dy5pZHBmLm9yZy8yMDA3L29wZiIgdmVyc2lvbj0iMy4wIiB1bmlxdWUtaWRlbnRpZmllcj0iaWQiPjxtZXRhZGF0YSB4bWxuczpkYz0iaHR0cDovL3B1cmwub3JnL2RjL2VsZW1lbnRzLzEuMS8iPjxkYzppZGVudGlmaWVyIGlkPSJpZCI+dXJuOnV1aWQ6MDAwMDAwMDAtMDAwMC00MDAwLTgwMDAtMDAwMDAwMDAwMDAxPC9kYzppZGVudGlmaWVyPjxkYzp0aXRsZT5UaGUgUGFwZXIgUGxhbmV0IChTeW50aGV0aWMgU21va2UgVGVzdCk8L2RjOnRpdGxlPjxkYzpsYW5ndWFnZT5lbjwvZGM6bGFuZ3VhZ2U+PG1ldGEgcHJvcGVydHk9ImRjdGVybXM6bW9kaWZpZWQiPjIwMjYtMDEtMDFUMDA6MDA6MDBaPC9tZXRhPjwvbWV0YWRhdGE+PG1hbmlmZXN0PjxpdGVtIGlkPSJuYXYiIGhyZWY9Im5hdi54aHRtbCIgbWVkaWEtdHlwZT0iYXBwbGljYXRpb24veGh0bWwreG1sIiBwcm9wZXJ0aWVzPSJuYXYiLz48aXRlbSBpZD0iY2hhcHRlciIgaHJlZj0iY2hhcHRlci54aHRtbCIgbWVkaWEtdHlwZT0iYXBwbGljYXRpb24veGh0bWwreG1sIi8+PC9tYW5pZmVzdD48c3BpbmU+PGl0ZW1yZWYgaWRyZWY9ImNoYXB0ZXIiLz48L3NwaW5lPjwvcGFja2FnZT5QSwMEFAAAAAAAAAAhXPp6NfzhAAAA4QAAAA4AAABFUFVCL25hdi54aHRtbDxodG1sIHhtbG5zPSJodHRwOi8vd3d3LnczLm9yZy8xOTk5L3hodG1sIiB4bWxuczplcHViPSJodHRwOi8vd3d3LmlkcGYub3JnLzIwMDcvb3BzIj48aGVhZD48dGl0bGU+Q29udGVudHM8L3RpdGxlPjwvaGVhZD48Ym9keT48bmF2IGVwdWI6dHlwZT0idG9jIj48b2w+PGxpPjxhIGhyZWY9ImNoYXB0ZXIueGh0bWwiPkNoYXB0ZXIgb25lPC9hPjwvbGk+PC9vbD48L25hdj48L2JvZHk+PC9odG1sPlBLAwQUAAAAAAAAACFchTTHoe8AAADvAAAAEgAAAEVQVUIvY2hhcHRlci54aHRtbDxodG1sIHhtbG5zPSJodHRwOi8vd3d3LnczLm9yZy8xOTk5L3hodG1sIj48aGVhZD48dGl0bGU+Q2hhcHRlciBvbmU8L3RpdGxlPjwvaGVhZD48Ym9keT48aDE+Q2hhcHRlciBvbmU8L2gxPjxwPk9uIGEgcGFwZXIgcGxhbmV0LCBhIHllbGxvdyBraXRlIGRyZXcgYSBzcXVhcmUgaW4gdGhlIHNreS4gVGhpcyB0ZXh0IHdhcyBpbnZlbnRlZCBvbmx5IHRvIHRlc3QgdGhlIHRyYW5zbGF0b3IuPC9wPjwvYm9keT48L2h0bWw+UEsBAhQAFAAAAAAAAAAhXG9hqywUAAAAFAAAAAgAAAAAAAAAAAAAAIABAAAAAG1pbWV0eXBlUEsBAhQAFAAAAAAAAAAhXHdXK5PqAAAA6gAAABYAAAAAAAAAAAAAAIABOgAAAE1FVEEtSU5GL2NvbnRhaW5lci54bWxQSwECFAAUAAAAAAAAACFcMFWePo0CAACNAgAADQAAAAAAAAAAAAAAgAFYAQAARVBVQi9ib29rLm9wZlBLAQIUABQAAAAAAAAAIVz6ejX84QAAAOEAAAAOAAAAAAAAAAAAAACAARAEAABFUFVCL25hdi54aHRtbFBLAQIUABQAAAAAAAAAIVyFNMeh7wAAAO8AAAASAAAAAAAAAAAAAACAAR0FAABFUFVCL2NoYXB0ZXIueGh0bWxQSwUGAAAAAAUABQAxAQAAPAYAAAAA', 'base64');
const rejection = 'Public smoke intake accepts only the project-generated synthetic EPUB.';

function assertPublicFixture(bytes) {
  if (!Buffer.isBuffer(bytes) || bytes.length !== fixtureByteCount ||
      createHash('sha256').update(bytes).digest('hex') !== fixtureDigest) {
    throw new Error(rejection);
  }
}

const n8nGate = [
  "const { createHash } = require('crypto');",
  'const items = $input.all();',
  'if (items.length !== 1 || !items[0].binary?.data) throw new Error(' + JSON.stringify(rejection) + ');',
  "const bytes = await this.helpers.getBinaryDataBuffer(0, 'data');",
  'if (!Buffer.isBuffer(bytes) || bytes.length !== ' + fixtureByteCount +
    " || createHash('sha256').update(bytes).digest('hex') !== " + JSON.stringify(fixtureDigest) + ') {',
  '  throw new Error(' + JSON.stringify(rejection) + ');',
  '}',
  'return items;',
].join('\n');

async function selfTest() {
  assertPublicFixture(example);
  const changed = Buffer.from(example);
  changed[80] ^= 1;
  assert.throws(() => assertPublicFixture(changed), { message: rejection });
  assert.throws(() => assertPublicFixture(example.subarray(1)), { message: rejection });
  assert.throws(() => assertPublicFixture(null), { message: rejection });
  const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
  const gate = new AsyncFunction('$input', 'require', n8nGate);
  const item = { binary: { data: { fileName: 'not-a-trust-signal.epub' } } };
  const simulate = (items, data) => gate.call(
    { helpers: { getBinaryDataBuffer: async (index, field) => {
      assert.equal(index, 0);
      assert.equal(field, 'data');
      return data;
    } } },
    { all: () => items },
    (name) => { assert.equal(name, 'crypto'); return { createHash }; },
  );
  assert.deepEqual(await simulate([item], example), [item]);
  for (const [items, bytes] of [
    [[item], changed],
    [[item], Buffer.alloc(0)],
    [[item], null],
    [[], example],
    [[{ json: { fixtureDigest } }], example],
    [[item, item], example],
  ]) {
    await assert.rejects(simulate(items, bytes), { message: rejection });
  }
  console.log('PASS: the synthetic EPUB is accepted; unknown bytes, missing binary, and batches are rejected.');
}

const [arg = '--self-test', target] = process.argv.slice(2);
if (arg === '--self-test') {
  await selfTest();
} else if (arg === '--write-fixture' && target) {
  assertPublicFixture(example);
  await writeFile(target, example, { flag: 'wx' });
} else if (arg === '--print-n8n-gate') {
  console.log(n8nGate);
} else {
  throw new Error('Usage: --self-test | --write-fixture <new.epub> | --print-n8n-gate');
}
