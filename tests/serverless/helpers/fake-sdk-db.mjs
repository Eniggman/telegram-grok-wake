export const sql = (strings, ...values) => {
  let text = '';
  const vals = [];
  for (let i = 0; i < strings.length; i++) {
    text += strings[i];
    if (i < values.length) {
      const v = values[i];
      if (v && typeof v === 'object' && '__raw' in v) text += v.__raw;
      else { text += '?'; vals.push(v); }
    }
  }
  return { text, values: vals };
};
sql.raw = (s) => ({ __raw: String(s) });
