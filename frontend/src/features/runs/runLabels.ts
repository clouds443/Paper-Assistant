/** Human labels for task types and the presets offered by the task form. */

export const TASK_TYPE_LABELS: Record<string, string> = {
  'research.question': '研究问答',
  deep_read: '精读',
  'paper.deep_read': '精读',
  screen: '初筛',
  'paper.screen': '初筛',
  translate: '翻译',
  'paper.translate': '翻译',
  'paper.resources.lookup': '代码与复现资料',
  'citation.explore': '引用链',
  'citation.navigate': '引用导航',
  'citation.locate': '引用定位',
  'index.build': '索引构建',
  'document.ingest': '论文解析',
  'document.ocr': '文字识别',
  'delivery.review': '文献综述',
  'delivery.graph': '知识图谱',
  'delivery.review_export': '综述导出',
  grounded_qa: '证据问答',
  literature_review: '综述',
  generic: '通用任务',
}

export function taskTypeLabel(value: string): string {
  return TASK_TYPE_LABELS[value] ?? value
}

export type TaskTypeOption = {
  value: string
  label: string
  description: string
}

export const TASK_TYPES: TaskTypeOption[] = [
  { value: 'deep_read', label: '精读', description: '逐节理解方法与实验，生成带证据的发现' },
  { value: 'screen', label: '初筛', description: '判断论文是否相关或是否值得入选' },
  { value: 'translate', label: '翻译', description: '翻译正文段落（自动选取，默认最多 20 段）' },
  { value: 'citation.explore', label: '引用链', description: '按自然语言查询引用关系与原文位置' },
]

export const MESSAGE_PRESETS = ['解释方法与实验设置', '总结贡献与局限', '对比两篇论文']
