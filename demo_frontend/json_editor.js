/* Field paths mapped to native JSON editor selections without executing input. */
(() => {
  function findPath(text, fieldPath) {
    JSON.parse(text);
    const entries = new Map();
    let offset = 0;
    const space = () => {
      while (/\s/.test(text[offset] || '\0')) offset++;
    };
    const string = () => {
      const start = offset++;
      while (offset < text.length) {
        const char = text[offset++];
        if (char === '\\') offset++;
        else if (char === '"') break;
      }
      return { value: JSON.parse(text.slice(start, offset)), start, end: offset };
    };
    const walk = (path, depth = 0) => {
      if (depth > 80) throw Error('JSON nesting exceeds editor limit');
      space();
      if (!entries.has(path.join('.')))
        entries.set(path.join('.'), { start: offset, end: offset + 1 });
      if (text[offset] === '{') {
        offset++;
        space();
        while (text[offset] !== '}') {
          const key = string();
          space();
          offset++;
          const next = [...path, key.value];
          entries.set(next.join('.'), { start: key.start, end: key.end });
          walk(next, depth + 1);
          space();
          if (text[offset] !== ',') break;
          offset++;
          space();
        }
        offset++;
      } else if (text[offset] === '[') {
        offset++;
        space();
        let index = 0;
        while (text[offset] !== ']') {
          walk([...path, String(index++)], depth + 1);
          space();
          if (text[offset] !== ',') break;
          offset++;
          space();
        }
        offset++;
      } else if (text[offset] === '"') string();
      else {
        while (offset < text.length && !/[\s,}\]]/.test(text[offset])) offset++;
      }
    };
    walk([]);
    let path = fieldPath === '$' ? '' : fieldPath;
    while (!entries.has(path) && path)
      path = path.includes('.') ? path.slice(0, path.lastIndexOf('.')) : '';
    const range = entries.get(path) || { start: 0, end: 1 };
    const before = text.slice(0, range.start);
    return {
      ...range,
      line: before.split('\n').length,
      column: range.start - before.lastIndexOf('\n'),
    };
  }
  function showError(editor, fieldPath, message, output) {
    let location;
    try {
      location = findPath(editor.value, fieldPath || '$');
    } catch {
      location = { start: 0, end: 1, line: 1, column: 1 };
    }
    editor.setAttribute('aria-invalid', 'true');
    editor.dataset.errorLine = String(location.line);
    editor.dataset.errorColumn = String(location.column);
    editor.focus();
    editor.setSelectionRange(location.start, location.end);
    editor.scrollTop = Math.max(
      0,
      (location.line - 3) * (parseFloat(getComputedStyle(editor).lineHeight) || 20),
    );
    output.textContent = `第 ${location.line} 行，第 ${location.column} 列：${message}`;
    return location;
  }
  window.CareJsonEditor = { findPath, showError };
})();
