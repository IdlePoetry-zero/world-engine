// Exact-match dictionaries for known system-authored tags. Unknown public text is kept verbatim so names and custom roles are never rewritten.
const OCCUPATION_LABELS: Record<string, string> = {
  vendor: '摊贩',
  mechanic: '机械技师',
  'bus driver': '公交司机',
  'social worker': '社工',
  'care worker': '照护员',
  student: '学生',
  'tenant advocate': '租户权益倡导者',
  cook: '厨师',
  analyst: '分析员',
  teacher: '教师',
  designer: '设计师',
  'data operator': '数据操作员',
  dispatcher: '调度员',
  'delivery rider': '配送骑手',
  librarian: '图书管理员',
  electrician: '电工',
  'repair technician': '维修技师',
  'warehouse associate': '仓库职员',
  'law clerk': '法律助理',
  nurse: '护士',
  'clinic receptionist': '诊所接待员',
  'security guard': '安保人员',
  bookkeeper: '簿记员',
}

const RELATIONSHIP_LABELS: Record<string, string> = {
  stranger: '陌生人',
  acquaintance: '熟人',
  colleague: '同事',
  neighbor: '邻里',
  friend: '好友',
  close_friend: '挚友',
  romantic_interest: '暧昧对象',
  partner: '爱人',
  family: '视为家人',
  rival: '竞争对手',
  disliked: '看不顺眼',
  enemy: '仇敌',
}

export function localizeKnownOccupationLabel(value: string): string {
  const key = value.trim().toLocaleLowerCase('en-US').replace(/\s+/g, ' ')
  return OCCUPATION_LABELS[key] ?? value
}

export function localizeKnownRelationshipLabel(value: string): string {
  const key = value.trim().toLocaleLowerCase('en-US').replace(/[\s-]+/g, '_')
  return RELATIONSHIP_LABELS[key] ?? value
}
