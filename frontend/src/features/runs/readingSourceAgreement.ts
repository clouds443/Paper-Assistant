// These checks can reject a contradiction. Passing them does not establish
// semantic support; the reader still gets the original text for comparison.
const units: [string, RegExp][] = [
  ['pp', /^(?:percentage points?\b|个百分点)/i], ['%', /^(?:%|percent(?:age)?\b|per cent\b)/i],
  ['ms', /^(?:milliseconds?\b|msecs?\b|ms\b|毫秒)/i], ['μs', /^(?:microseconds?\b|[μu]s\b|微秒)/i],
  ['s', /^(?:seconds?\b|secs?\b|s\b|秒)/i], ['min', /^(?:minutes?\b|mins?\b|分钟)/i],
  ['h', /^(?:hours?\b|hrs?\b|h\b|小时)/i],
  ['°C', /^(?:°\s*c\b|degrees? Celsius\b|摄氏度)/i], ['°F', /^(?:°\s*f\b|degrees? Fahrenheit\b|华氏度)/i],
  ['m/s', /^(?:m\s*\/\s*s\b|米每秒|米\/秒)/i],
  ['mm', /^(?:mm\b|millimet(?:er|re)s?\b|毫米)/i], ['cm', /^(?:cm\b|centimet(?:er|re)s?\b|厘米)/i],
  ['km', /^(?:km\b|kilomet(?:er|re)s?\b|千米|公里)/i], ['m', /^(?:m\b|met(?:er|re)s?\b|米)/i],
  ['mg', /^(?:mg\b|milligrams?\b|毫克)/i], ['kg', /^(?:kg\b|kilograms?\b|千克|公斤)/i],
  ['g', /^(?:g\b|grams?\b|克)/i], ['kHz', /^(?:kHz\b|kilohertz\b|千赫兹)/i], ['Hz', /^(?:Hz\b|hertz\b|赫兹)/i],
]
function percentNumber(value: string) {
  if (/^\d/.test(value)) return value
  const digits = '零一二三四五六七八九'
  const [whole, fraction] = value.replace(/〇/g,'零').replace(/两/g,'二').split('点')
  let total = 0, digit = 0
  for (const char of whole) {
    const scale = ({十:10, 百:100, 千:1000} as Record<string,number>)[char]
    if (scale) { total += (digit || 1) * scale; digit = 0 }
    else digit = digits.indexOf(char)
  }
  return String(total + digit) + (fraction ? '.' + [...fraction].map(c => digits.indexOf(c)).join('') : '')
}

function quantities(text: string) {
  const normalized = text.normalize('NFKC')
    .replace(/(?<=\d),(?=\d{3}(?!\d))/g,'')
    .replace(/百分之\s*([\d.]+|[〇零一二两三四五六七八九十百千点]+)/g, (_,n:string) => percentNumber(n)+'%')
    .replace(/[−﹣]|负(?=\s*\d)/g,'-').replace(/正(?=\s*\d)/g,'+')
  return [...normalized.matchAll(/(?<![\da-z])([+-]?\s*(?:\d+(?:\.\d+)?|\.\d+)(?:e[+-]?\d+)?)/gi)].map(match => {
    const suffix = normalized.slice(match.index! + match[0].length).trimStart()
    const unit = units.find(([,pattern]) => pattern.test(suffix))?.[0] ?? ''
    const value = Number(match[1].replace(/\s/g,''))
    return JSON.stringify([value,unit])
  })
}

function negatedPredicates(text: string) {
  const english = text.toLowerCase().replace(/n['’]t\b/g,' not').replace(/\bcannot\b/g,'can not').replace(/\bnot only\b/g,'')
  const negative = new Set<string>()
  for (const match of english.matchAll(/\b(?:not|never|no|fail(?:ed|s)? to|unable to)\s+(?:(?:be|been|significantly|substantially|consistently)\s+)*([a-z]+)/g))
    negative.add(stem(match[1]))
  for (const match of text.matchAll(/(?:没有|未能|不曾|无法|不能|未|不)(?:显著|明显|有效|持续|进一步)?(改善|改进|提高|提升|增加|降低|减少|支持|检测|发现|验证)/g))
    negative.add(match[1])
  return negative
}
function stem(word: string) {
  return word.replace(/(?:ments?|ing|ed|s)$/,'').replace(/e$/,'')
}

export function wordingConflict(claim: string, original: string) {
  const available = new Set(quantities(original))
  if (quantities(claim).some(value => !available.has(value))) return '原句未覆盖结论中的数值、符号或单位'
  if (/\p{Script=Han}/u.test(claim) !== /\p{Script=Han}/u.test(original)) return
  const negClaim = negatedPredicates(claim), negOriginal = negatedPredicates(original)
  for (const [negative,otherNegative,otherText] of [
    [negClaim,negOriginal,original],[negOriginal,negClaim,claim],
  ] as const) {
    const words = new Set((otherText.toLowerCase().match(/[a-z]+/g) ?? []).map(stem))
    for (const verb of negative) {
      const mentioned = /\p{Script=Han}/u.test(verb) ? otherText.includes(verb) : words.has(verb)
      if (mentioned && !otherNegative.has(verb)) return '原句与结论对同一行为的肯定或否定不一致'
    }
  }
}
