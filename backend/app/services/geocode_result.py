"""Parse the installed maps_geo response and the native Amap REST shape."""
import json
import re
from app.models.schemas import Location
from .planning_route_input import valid_location
from .planning_decisions import PlanningDecisionRequired
from .tool_gateway import ToolOperationError, TOOL_INVALID_RESPONSE, TOOL_PROVIDER_REJECTED


def parse_geocodes(text):
    match = re.search(r'\{.*\}', text, re.DOTALL)
    try:
        data = json.loads(match.group() if match else text)
    except (ValueError, TypeError, AttributeError) as exc:
        raise ToolOperationError(TOOL_INVALID_RESPONSE, retryable=False) from exc
    if not isinstance(data, dict):
        raise ToolOperationError(TOOL_INVALID_RESPONSE, retryable=False)
    if data.get('error') or str(data.get('status', '1')) == '0':
        raise ToolOperationError(TOOL_PROVIDER_REJECTED, retryable=False)
    rows = data.get('geocodes', data.get('return'))
    if not isinstance(rows, list):
        raise ToolOperationError(TOOL_INVALID_RESPONSE, retryable=False)
    found = []
    for row in rows:
        try:
            loc = row['location']
            if isinstance(loc, str):
                x, y = loc.split(',')
                loc = {'longitude': float(x), 'latitude': float(y)}
            if not valid_location(loc):
                raise ValueError('invalid coordinate')
            item = {'location': loc, 'level': str(row.get('level') or ''),
                    'label': str(row.get('formatted_address') or row.get('district') or row.get('city') or '地点')}
            if item not in found:
                found.append(item)
        except (ValueError, TypeError, KeyError):
            raise ToolOperationError(TOOL_INVALID_RESPONSE, retryable=False)
    return found


def unique_geocode(rows):
    if not rows:
        return None
    locations = {(r['location']['longitude'], r['location']['latitude']) for r in rows}
    if len(locations) != 1 or rows[0]['level'] in {'国家', '省', '市', '区县', '乡镇', '村庄'}:
        raise PlanningDecisionRequired('address_ambiguous', '地点还不够明确，请补充校区、校门或具体街道门牌。',
            choices=['我来补充具体地点'], diagnostics={'candidate_count': len(rows)})
    return Location(**rows[0]['location'])
