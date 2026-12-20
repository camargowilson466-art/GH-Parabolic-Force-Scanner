"""Resolución de dirección del laboratorio; no altera indicadores ni estrategias."""

def normalize_side(value):
    side=str(value or '').strip().upper()
    return side if side in ('LONG','SHORT') else None

def infer_analysis_side(analysis):
    if not isinstance(analysis,dict) or not analysis.get('sufficient'):
        return None
    state=str((analysis.get('scenario') or {}).get('state',''))
    if state == 'RUPTURA ALCISTA (2 CIERRES)':
        return 'LONG'
    if state == 'RUPTURA BAJISTA (2 CIERRES)':
        return 'SHORT'
    return None

def resolve_side(mode, analysis):
    if mode in ('LONG','SHORT'):
        return mode
    return infer_analysis_side(analysis) if mode=='AUTO' else None
