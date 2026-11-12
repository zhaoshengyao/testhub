import { describe, it, expect } from 'vitest'
import { buildExcelRows, buildMarkdownTable, formatTextForList } from '@/utils/exportCases'

const sampleCases = [
  {
    caseId: 'TC-001',
    scenario: '用户登录',
    precondition: '已注册账号',
    steps: '输入账号密码<br>点击登录',
    expected: '登录成功',
    priority: 'P1'
  },
  {
    caseId: 'TC-002',
    scenario: '标题含|管道符',
    precondition: 'a<br>b',
    steps: 'x',
    expected: '多行\n内容',
    priority: 'P2'
  }
]

describe('formatTextForList', () => {
  it('将 <br> 标签替换为换行符', () => {
    expect(formatTextForList('a<br>b<br/>c')).toBe('a\nb\nc')
  })
  it('空值返回空串', () => {
    expect(formatTextForList('')).toBe('')
    expect(formatTextForList(null)).toBe('')
    expect(formatTextForList(undefined)).toBe('')
  })
})

describe('buildExcelRows', () => {
  const header = ['编号', '标题', '前置', '步骤', '预期', '优先级']
  it('首行为表头，后续每行对应一条用例', () => {
    const rows = buildExcelRows(sampleCases, header)
    expect(rows[0]).toEqual(header)
    expect(rows.length).toBe(sampleCases.length + 1)
  })
  it('caseId 缺失时回退为 TC 前缀零填充编号', () => {
    const rows = buildExcelRows([{ scenario: 'x', priority: 'P3' }], header)
    expect(rows[1][0]).toBe('TC001')
  })
  it('前置/步骤/预期中的 <br> 被转成换行', () => {
    const rows = buildExcelRows(sampleCases, header)
    // rows[0]=表头, rows[1]=TC-001, rows[2]=TC-002
    expect(rows[1][3]).toBe('输入账号密码\n点击登录')
    expect(rows[2][2]).toBe('a\nb')
    expect(rows[2][3]).toBe('x')
  })
  it('优先级缺失时回退 P2', () => {
    const rows = buildExcelRows([{ scenario: 'y' }], header)
    expect(rows[1][5]).toBe('P2')
  })
  it('快照一致性', () => {
    expect(buildExcelRows(sampleCases, header)).toMatchSnapshot()
  })
})

describe('buildMarkdownTable', () => {
  it('包含标题与表头', () => {
    const md = buildMarkdownTable(sampleCases, '需求标题')
    expect(md).toContain('# 需求标题')
    expect(md).toContain('| 编号 | 标题 | 前置条件 | 执行步骤 | 预期结果 | 优先级 |')
  })
  it('管道符被转义为 \\|，不会破坏表格', () => {
    const md = buildMarkdownTable(sampleCases, 'T')
    expect(md).toContain('标题含\\|管道符')
    expect(md).not.toContain('标题含|管道符')
  })
  it('前置中的 <br> 在 markdown 单元格内保留为 <br>', () => {
    const md = buildMarkdownTable(sampleCases, 'T')
    expect(md).toContain('a<br>b')
  })
  it('多行预期在 markdown 单元格内以 <br> 连接', () => {
    const md = buildMarkdownTable(sampleCases, 'T')
    expect(md).toContain('多行<br>内容')
    expect(md).not.toContain('多行\n内容')
  })
  it('caseId 缺失时回退 TC 编号', () => {
    const md = buildMarkdownTable([{ scenario: 'x', priority: 'P3' }], 'T')
    expect(md).toContain('| TC001 |')
  })
  it('快照一致性', () => {
    expect(buildMarkdownTable(sampleCases, '需求标题')).toMatchSnapshot()
  })
})
