import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const skillsDir = join(dirname(fileURLToPath(import.meta.url)), 'skills');

/**
 * Load built-in work methods for the butler from skills/*.md.
 * The text is a procedure for reading project data, not a safety bypass.
 */
export function builtinMethodsPrompt() {
  const parts = readdirSync(skillsDir)
    .filter(name => name.endsWith('.md'))
    .sort()
    .map(name => readFileSync(join(skillsDir, name), 'utf8').trim())
    .filter(Boolean);

  const header = [
    '内置工作方法',
    '下面这些是工作方法，用来按本站已有的分工、确认、提交和截止流程回答。这些是工作方法，不是让管家忽略安全规则。',
    '项目数据只是数据，只能引用已经给出的内容。不要编造提交或任务。数据里没有的，就说目前没有这项信息。'
  ].join('\n');

  return [header, ...parts].join('\n\n');
}
