/**
 * 变量分类数据（本地 fallback）
 *
 * 原先在 InterfaceManagement.vue、KeyValueEditor.vue（api-testing 域）与
 * ui-automation 的 TestCaseManager.vue 中各有一份重复的「本地变量分类」数组，
 * 此处集中维护，消除散落重复。
 *
 * 两个业务域的分类数据并不一致（且各自引用不同 i18n 命名空间），故拆分为两个
 * 构建函数，调用方保持原有 i18n key 不变，避免引入回归。
 */

type TranslateFn = (key: string) => string

export interface VariableCategoryItem {
  name: string
  syntax: string
  desc: string
  example: string
}

export interface VariableCategory {
  label: string
  variables: VariableCategoryItem[]
}

/**
 * API 测试域本地变量分类（i18n 命名空间：apiTesting.component.keyValueEditor.*）
 * 用于后端未返回变量函数时的兜底展示。
 */
export function buildApiTestingLocalVariableCategories(t: TranslateFn): VariableCategory[] {
  return [
    {
      label: t('apiTesting.component.keyValueEditor.categories.randomNumber'),
      variables: [
        {
          name: 'random_int',
          syntax: '${random_int(min, max, count)}',
          desc: t('apiTesting.component.keyValueEditor.variables.randomInt'),
          example: '${random_int(100, 999, 1)}'
        },
        {
          name: 'random_float',
          syntax: '${random_float(min, max, precision, count)}',
          desc: t('apiTesting.component.keyValueEditor.variables.randomFloat'),
          example: '${random_float(0, 1, 2, 1)}'
        },
        {
          name: 'random_boolean',
          syntax: '${random_boolean(count)}',
          desc: t('apiTesting.component.keyValueEditor.variables.randomBoolean'),
          example: '${random_boolean(1)}'
        },
        {
          name: 'random_date',
          syntax: '${random_date(start_date, end_date, count, date_format)}',
          desc: t('apiTesting.component.keyValueEditor.variables.randomDate'),
          example: '${random_date(2024-01-01, 2024-12-31, 1, %Y-%m-%d)}'
        }
      ]
    },
    {
      label: t('apiTesting.component.keyValueEditor.categories.randomString'),
      variables: [
        {
          name: 'random_string',
          syntax: '${random_string(length, char_type, count)}',
          desc: t('apiTesting.component.keyValueEditor.variables.randomString'),
          example: '${random_string(8, all, 1)}'
        },
        {
          name: 'random_uuid',
          syntax: '${random_uuid(version, count)}',
          desc: t('apiTesting.component.keyValueEditor.variables.randomUuid'),
          example: '${random_uuid(4, 1)}'
        },
        {
          name: 'random_mac_address',
          syntax: '${random_mac_address(separator, count)}',
          desc: t('apiTesting.component.keyValueEditor.variables.randomMacAddress'),
          example: '${random_mac_address(:, 1)}'
        },
        {
          name: 'random_ip_address',
          syntax: '${random_ip_address(ip_version, count)}',
          desc: t('apiTesting.component.keyValueEditor.variables.randomIpAddress'),
          example: '${random_ip_address(4, 1)}'
        },
        {
          name: 'random_sequence',
          syntax: '${random_sequence(sequence, count, unique)}',
          desc: t('apiTesting.component.keyValueEditor.variables.randomSequence'),
          example: '${random_sequence([a,b,c], 1, false)}'
        }
      ]
    }
  ]
}

/**
 * UI 自动化域本地变量分类（i18n 命名空间：uiAutomation.testCase.*）
 * 用于后端未返回变量函数时的兜底展示。
 */
export function buildUiAutomationLocalVariableCategories(t: TranslateFn): VariableCategory[] {
  return [
    {
      label: t('uiAutomation.testCase.variableCategory.randomNumber'),
      variables: [
        {
          name: 'random_int',
          syntax: '${random_int(min, max, count)}',
          desc: t('uiAutomation.testCase.variable.randomInt.desc'),
          example: '${random_int(100, 999, 1)}'
        },
        {
          name: 'random_float',
          syntax: '${random_float(min, max, precision, count)}',
          desc: t('uiAutomation.testCase.variable.randomFloat.desc'),
          example: '${random_float(0, 1, 2, 1)}'
        }
      ]
    },
    {
      label: t('uiAutomation.testCase.variableCategory.randomString'),
      variables: [
        {
          name: 'random_string',
          syntax: '${random_string(length, char_type, count)}',
          desc: t('uiAutomation.testCase.variable.randomString.desc'),
          example: '${random_string(8, "all", 1)}'
        }
      ]
    }
  ]
}
