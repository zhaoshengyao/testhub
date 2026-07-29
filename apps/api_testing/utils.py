import json

from .execution_engine import ApiExecutionEngine
from .models import RequestHistory
from .schema_validator import validate_response
from apps.core.variable_resolver import VariableResolver


def execute_assertions(response, assertions):
    """Execute configured assertions against a response."""
    results = []

    for assertion in assertions:
        result = {
            'name': assertion.get('name', 'Unnamed Assertion'),
            'type': assertion.get('type'),
            'passed': False,
            'expected': assertion.get('expected'),
            'actual': None,
            'error': None,
        }

        try:
            assertion_type = assertion.get('type')
            expected = assertion.get('expected')
            actual = None
            passed = False

            if assertion_type == 'status_code':
                actual = response.status_code
                passed = actual == expected

            elif assertion_type == 'response_time':
                actual = assertion.get('actual_time')
                passed = actual <= expected if actual is not None else False

            elif assertion_type == 'contains':
                text = response.text or ''
                pattern = str(expected)
                actual = text[:200] + '...' if len(text) > 200 else text
                passed = pattern in str(text)

            elif assertion_type == 'json_path':
                json_path = assertion.get('json_path', '')
                expected_value = assertion.get('expected')

                content_type = response.headers.get('content-type', '').lower()
                if 'application/json' not in content_type:
                    raise ValueError(f'Response is not JSON. content-type={content_type}')

                if not json_path:
                    raise ValueError('JSONPath is required')

                response_json = json.loads(response.text)
                from jsonpath_ng import parse
                matches = parse(json_path).find(response_json)
                actual = matches[0].value if matches else None
                passed = str(actual) == str(expected_value)

            elif assertion_type == 'header':
                header_name = assertion.get('header_name', '')
                expected_value = assertion.get('expected_value')
                actual = response.headers.get(header_name)
                passed = actual == expected_value

            elif assertion_type == 'equals':
                actual = response.text.strip()
                passed = actual == str(expected).strip()

            elif assertion_type == 'json_schema':
                # 断言值即 schema；若未提供则尝试从 assertion 的 schema 字段取
                schema = assertion.get('schema') or expected
                if not schema or not isinstance(schema, dict):
                    raise ValueError('json_schema 断言需要提供 schema（dict），可通过 expected 或 schema 字段传入')

                content_type = response.headers.get('content-type', '').lower()
                if 'application/json' not in content_type:
                    raise ValueError(f'Response is not JSON. content-type={content_type}')

                response_json = json.loads(response.text)
                result_obj = validate_response(response_json, schema)
                passed = result_obj.passed
                if passed:
                    actual = 'JSON 结构符合 schema'
                else:
                    actual = f'校验失败: {result_obj.first_error_message}'
                    result['error_path'] = result_obj.first_error_path

            if result['actual'] is None:
                result['actual'] = actual
            result['passed'] = passed

        except Exception as exc:
            result['error'] = str(exc)
            result['passed'] = False

        results.append(result)

    return results


def execute_test_suite(test_suite, environment, executed_by):
    """Execute a suite through the unified execution engine."""
    try:
        engine = ApiExecutionEngine()
        result = engine.execute_test_suite(
            test_suite=test_suite,
            executed_by=executed_by,
            environment=environment,
        )
        return {
            'success': result['success'],
            'execution_id': result['execution'].id,
            'passed_count': result['passed_count'],
            'failed_count': result['failed_count'],
            'total_count': result['total_count'],
            'results': result['results'],
            'context_snapshot': result['context_snapshot'],
        }
    except Exception as exc:
        return {
            'success': False,
            'error': str(exc),
        }


def execute_api_request(api_request, environment, executed_by):
    """Execute a single request through the unified execution engine."""
    try:
        engine = ApiExecutionEngine()
        result = engine.execute_api_request(
            api_request=api_request,
            environment=environment,
            executed_by=executed_by,
        )
        return {
            'success': True,
            'history_id': result['history'].id,
            'status_code': result['response'].status_code,
            'response_time': result['response_time'],
            'assertions_results': result['assertions_results'],
            'response_data': result['response_data'],
        }
    except Exception as exc:
        return {
            'success': False,
            'error': str(exc),
        }


def _replace_variables(text, variables):
    """Replace {{var}} references using environment-style values."""
    if not isinstance(text, str):
        return text

    result = text
    for key, value in (variables or {}).items():
        if isinstance(value, dict):
            replacement = str(value.get('currentValue', '') or value.get('initialValue', ''))
        else:
            replacement = str(value) if value is not None else ''
        result = result.replace(f'{{{{{key}}}}}', replacement)
    return result


def _replace_variables_in_dict(data, variables):
    if isinstance(data, dict):
        return {k: _replace_variables_in_dict(v, variables) for k, v in data.items()}
    if isinstance(data, list):
        return [_replace_variables_in_dict(item, variables) for item in data]
    if isinstance(data, str):
        return _replace_variables(data, variables)
    return data


def _resolve_variables_in_dict(data, resolver):
    if isinstance(data, dict):
        return {k: _resolve_variables_in_dict(v, resolver) for k, v in data.items()}
    if isinstance(data, list):
        return [_resolve_variables_in_dict(item, resolver) for item in data]
    if isinstance(data, str):
        return resolver.resolve(data)
    return data
