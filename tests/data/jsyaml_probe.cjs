const yaml = require('js-yaml');
const legacySetTag = yaml.defineMappingTag('tag:yaml.org,2002:set', {
  ...yaml.legacyMapTag, identify: yaml.setTag.identify, represent: yaml.setTag.represent,
  addPair: (c, k, v) => (v !== null ? 'cannot resolve a set item' : yaml.legacyMapTag.addPair(c, k, null)),
});
const S = yaml.CORE_SCHEMA.withTags(yaml.mergeTag, yaml.binaryTag, yaml.timestampTag, yaml.omapTag, yaml.pairsTag, legacySetTag);
const scalars = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const out = scalars.map(s => { try { const d = yaml.loadAll('v: ' + s, {schema: S})[0]; const v = d.v;
  return {t: v === null ? 'null' : typeof v, v: typeof v === 'number' ? (Object.is(v,-0) ? '-0' : String(v)) : (v instanceof Date ? 'date' : String(v))}; } catch (e) { return {t: 'ERR', v: e.message.split('\n')[0]}; } });
console.log(JSON.stringify(out));
