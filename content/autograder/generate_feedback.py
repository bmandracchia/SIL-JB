"""Generate private, individual PDF feedback from an autograder workbook.

Usage: python generate_feedback.py activities/tema_1/private
       python generate_feedback.py grading_workbook.xlsx --answer-key answer_key.csv

Run after saving manual_score and comment in Excel. The original workbook is
not changed and student code is never executed. Use the same key/config used
for grading. No answer key, private test code or raw tracebacks are disclosed.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from xml.sax.saxutils import escape

from openpyxl import load_workbook
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer, Table,
                                TableStyle, KeepTogether)
import matplotlib

from evaluate_submissions import (load_csv, build_answer_key, load_grading_config,
                                  question_settings, one_metadata_value,
                                  normalize_code_tests)


NAVY = colors.HexColor('#17354A')
TEAL = colors.HexColor('#176B71')
GRAY = colors.HexColor('#52616C')
PALE = colors.HexColor('#EDF3F5')


def as_text(value):
    return '' if value is None else str(value)


def number(value, label):
    if isinstance(value, bool) or value is None or value == '':
        raise ValueError(f'{label}: puntuación vacía o inválida')
    try:
        result = float(value)
    except (ValueError, TypeError) as exc:
        raise ValueError(f'{label}: puntuación no numérica') from exc
    if not math.isfinite(result):
        raise ValueError(f'{label}: puntuación no finita')
    return result


def checked_score(value, maximum, label):
    score = number(value, label)
    if score < 0 or score > maximum + 1e-6:
        raise ValueError(f'{label}: {score} fuera del intervalo [0, {maximum}]')
    return min(score, maximum)


def close(a, b):
    return math.isclose(a, b, rel_tol=0, abs_tol=1e-5)


def sheet_rows(wb, name, required):
    if name not in wb.sheetnames:
        raise ValueError(f'Falta la hoja {name}')
    rows = iter(wb[name].values)
    headers = list(next(rows, ()))
    if len(set(headers)) != len(headers) or None in headers:
        raise ValueError(f'{name}: cabeceras inválidas o duplicadas')
    if not set(required).issubset(headers):
        raise ValueError(f'{name}: faltan columnas {sorted(set(required)-set(headers))}')
    return [dict(zip(headers, row)) for row in rows if any(v is not None for v in row)]


def fmt(value):
    return f'{value:.2f}'.replace('.', ',')


def safe_text(value):
    # Treat all student and teacher strings as literal text, not markup.
    return escape(re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', as_text(value))).replace('\n', '<br/>')


def answer_text(value):
    try:
        value = json.loads(as_text(value))
    except (ValueError, TypeError):
        return as_text(value)
    if value is None:
        return 'Sin respuesta'
    if isinstance(value, str):
        return value or 'Sin respuesta'
    return json.dumps(value, ensure_ascii=False)


def filename_part(value):
    return (re.sub(r'[^\w.-]+', '_', as_text(value)).strip('._') or 'student')[:100]


def read_results(workbook, key_path, config_path):
    key_df = load_csv(key_path)
    key = build_answer_key(key_df)
    if not key:
        raise ValueError('La plantilla de respuestas está vacía')
    config = load_grading_config(config_path)
    if set(config['QUESTION_CONFIG']) - set(key):
        raise ValueError('La configuración contiene preguntas ajenas a la plantilla')
    settings = {qid: question_settings(qid, info['question_type'], config)
                for qid, info in key.items()}
    maximum = sum(s['points'] for s in settings.values())
    if maximum <= 0:
        raise ValueError('La actividad debe tener una puntuación máxima positiva')
    # Read literal cells, never cached formula values. In particular, a blank
    # manual score is NOT zero, even if the linked Excel formula displays 0.
    wb = load_workbook(workbook, data_only=False, read_only=True)
    try:
        grades = sheet_rows(wb, 'grades', {'submission_file', 'status', 'max_score',
                                           'automatic_score', *key})
        manual = sheet_rows(wb, 'manual_grading', {'submission_file', 'question_id',
                                                   'max_points', 'manual_score', 'comment', 'answer'})
        tests = (sheet_rows(wb, 'code_tests', {'submission_file', 'question_id',
                                              'test_index', 'test_name', 'status', 'question_score',
                                              'test_scoring', 'question_points'})
                 if 'code_tests' in wb.sheetnames else [])
    finally:
        wb.close()
    m = defaultdict(list)
    t = defaultdict(list)
    for row in manual:
        m[(as_text(row['submission_file']), as_text(row['question_id']))].append(row)
    for row in tests:
        t[(as_text(row['submission_file']), as_text(row['question_id']))].append(row)
    ids = Counter(as_text(r.get('student_id')).strip().casefold() for r in grades
                  if r['status'] == 'GRADED')
    files = Counter(as_text(r['submission_file']) for r in grades)
    assignment = one_metadata_value(key_df, 'assignment_id')
    version = one_metadata_value(key_df, 'assignment_version')
    reports, skipped = [], []
    for row in grades:
        file = as_text(row['submission_file'])
        try:
            if row['status'] != 'GRADED':
                raise ValueError('entrega con error de evaluación')
            sid = as_text(row.get('student_id')).strip()
            if not sid:
                raise ValueError('falta student_id')
            if ids[sid.casefold()] != 1 or files[file] != 1:
                raise ValueError('identificador de estudiante o entrega duplicado')
            for field, expected in [('assignment_id', assignment), ('assignment_version', version)]:
                if expected and as_text(row.get(field)).strip() != expected:
                    raise ValueError(f'{field} no coincide con la plantilla')
            if not close(number(row['max_score'], 'max_score'), maximum):
                raise ValueError('puntuación máxima incompatible con la configuración')
            details = []
            for qid, s in settings.items():
                points, mode = s['points'], s['mode']
                d = {'qid': qid, 'max': points, 'mode': mode, 'comment': '', 'tests': [], 'answer': None}
                ms, ts = m[(file, qid)], t[(file, qid)]
                if mode == 'manual':
                    if len(ms) != 1 or ts:
                        raise ValueError(f'{qid}: registro manual ausente o ambiguo')
                    record = ms[0]
                    if not close(number(record['max_points'], qid), points):
                        raise ValueError(f'{qid}: máximo manual incompatible')
                    if record['manual_score'] is None or record['manual_score'] == '':
                        raise ValueError(f'{qid}: corrección manual pendiente')
                    raw_score = record['manual_score']
                    if isinstance(raw_score, bool) or not isinstance(raw_score, (int, float)):
                        raise ValueError(f'{qid}: la nota manual debe ser un número, no texto ni fórmula')
                    if not math.isfinite(raw_score) or not 0 <= raw_score <= points:
                        raise ValueError(f'{qid}: nota manual fuera de rango')
                    d['score'] = float(raw_score)
                    d['comment'] = as_text(record['comment'])
                    d['answer'] = answer_text(record['answer'])
                else:
                    if ms:
                        raise ValueError(f'{qid}: modo de corrección incompatible')
                    d['score'] = checked_score(row[qid], points, qid)
                    if mode == 'code':
                        expected_tests = normalize_code_tests(s)
                        indices = [number(x['test_index'], qid) for x in ts]
                        if sorted(indices) != list(range(1, len(expected_tests)+1)):
                            raise ValueError(f'{qid}: resultados de tests incompletos o duplicados')
                        for test in ts:
                            index = int(test['test_index'])
                            if (test['status'] not in {'PASS','FAIL','ERROR','TIMEOUT','NOT_RUN'} or
                                test['test_name'] != expected_tests[index-1]['name'] or
                                test['test_scoring'] != s['test_scoring'] or
                                not close(number(test['question_points'], qid), points) or
                                not close(number(test['question_score'], qid), d['score'])):
                                raise ValueError(f'{qid}: datos de tests incompatibles')
                        passed = sum(x['status'] == 'PASS' for x in ts)
                        fraction = (float(passed == len(ts)) if s['test_scoring'] == 'all'
                                    else passed / len(ts))
                        if not close(d['score'], points*fraction):
                            raise ValueError(f'{qid}: puntuación de tests incoherente')
                        d['tests'] = sorted(ts, key=lambda x: int(x['test_index']))
                        d['scoring'] = s['test_scoring']
                    elif ts:
                        raise ValueError(f'{qid}: tests inesperados')
                details.append(d)
            auto = sum(d['score'] for d in details if d['mode'] != 'manual')
            if not close(auto, number(row['automatic_score'], 'automatic_score')):
                raise ValueError('la suma automática no coincide con el Excel')
            reports.append({'student_id': sid, 'name': as_text(row.get('student_name')),
                            'group': as_text(row.get('group')), 'assignment': assignment,
                            'version': version, 'questions': details, 'maximum': maximum,
                            'total': sum(d['score'] for d in details)})
        except (ValueError, KeyError, TypeError) as exc:
            skipped.append((file, str(exc)))
    return reports, skipped


def make_styles():
    # DejaVu Sans is distributed with matplotlib, already in autograder-env.
    fonts = Path(matplotlib.get_data_path()) / 'fonts' / 'ttf'
    for name, file in [('FeedbackSans','DejaVuSans.ttf'),('FeedbackBold','DejaVuSans-Bold.ttf')]:
        if name not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(name, str(fonts / file)))
    pdfmetrics.registerFontFamily('FeedbackSans', normal='FeedbackSans', bold='FeedbackBold')
    base = dict(fontName='FeedbackSans', fontSize=9.5, leading=14, textColor=NAVY, splitLongWords=True)
    return {
        'body': ParagraphStyle('Body', **base),
        'small': ParagraphStyle('Small', **{**base, 'fontSize':8.3, 'leading':12, 'textColor':GRAY}),
        'title': ParagraphStyle('Title', **{**base, 'fontName':'FeedbackBold','fontSize':23,'leading':29}),
        'section': ParagraphStyle('Section', **{**base,'fontName':'FeedbackBold','fontSize':12,'leading':17,'spaceBefore':13,'spaceAfter':6,'keepWithNext':True}),
        'label': ParagraphStyle('Label', **{**base,'fontName':'FeedbackBold','fontSize':8,'leading':12,'textColor':GRAY}),
        'big': ParagraphStyle('Big', **{**base,'fontName':'FeedbackBold','fontSize':23,'leading':29,'textColor':TEAL}),
        'th': ParagraphStyle('TH', **{**base,'fontName':'FeedbackBold','fontSize':8.5,'leading':12,'textColor':colors.white}),
        'cell': ParagraphStyle('Cell', **{**base,'fontSize':8.5,'leading':12}),
        'num': ParagraphStyle('Num', **{**base,'fontSize':8.5,'leading':12,'alignment':TA_RIGHT}),
    }


def make_pdf(report, path, *, show_test_names=False, show_manual_answers=False):
    styles = make_styles()
    def p(value, style='body'):
        return Paragraph(safe_text(value), styles[style])
    def section(value):
        return p(value, 'section')
    questions = report['questions']
    total, maximum = report['total'], report['maximum']
    auto = sum(q['score'] for q in questions if q['mode'] != 'manual')
    manual = total-auto
    auto_max = sum(q['max'] for q in questions if q['mode'] != 'manual')
    manual_max = maximum-auto_max
    full = sum(q['max'] > 0 and close(q['score'], q['max']) for q in questions)
    partial = sum(q['max'] > 0 and q['score'] > 0 and not close(q['score'], q['max']) for q in questions)
    zero = sum(q['max'] > 0 and q['score'] == 0 for q in questions)
    story = [p('AUTOGRADER  /  RESULTADO INDIVIDUAL', 'label'), Spacer(1, 4),
             p('Informe de evaluación', 'title'), Spacer(1, 7),
             p(f"Actividad: {report['assignment'] or 'Sin identificador'}  ·  Versión: {report['version'] or '—'}"),
             p(f"Estudiante: {report['name'] or report['student_id']}  ·  NIA: {report['student_id']}" )]
    if report['group']:
        story.append(p('Grupo: '+report['group']))
    story.append(Spacer(1, 12))
    cards = Table([[p('NOTA FINAL', 'label'), p('PUNTOS OBTENIDOS', 'label'), p('PORCENTAJE', 'label')],
                   [p(fmt(10*total/maximum)+' / 10','big'),p(fmt(total)+' / '+fmt(maximum),'body'),p(fmt(100*total/maximum)+' %','body')]], colWidths=[61*mm,58*mm,55*mm])
    cards.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,-1),PALE),('VALIGN',(0,0),(-1,-1),'MIDDLE'),
                              ('TOPPADDING',(0,0),(-1,0),10),('BOTTOMPADDING',(0,1),(-1,1),12),('LEFTPADDING',(0,0),(-1,-1),10)]))
    story.extend([cards, Spacer(1, 8),p(f'Automática: {fmt(auto)}/{fmt(auto_max)}  ·  Manual: {fmt(manual)}/{fmt(manual_max)}','small'),
                  p(f'Puntuación completa: {full}  ·  Parcial: {partial}  ·  Sin puntos: {zero}','small'), section('Resultados por pregunta')])
    labels = {'auto':'Automática','manual':'Manual','code':'Código'}
    data = [[p(x,'th') for x in ['Pregunta','Corrección','Puntos','Máximo','Resultado']]]
    for q in questions:
        status = ('Sin ponderación' if q['max']==0 else 'Completa' if close(q['score'], q['max'])
                  else 'Parcial' if q['score']>0 else 'Sin puntos')
        data.append([p(q['qid'],'cell'),p(labels[q['mode']],'cell'),p(fmt(q['score']),'num'),p(fmt(q['max']),'num'),p(status,'cell')])
    table = Table(data,colWidths=[32*mm,38*mm,27*mm,27*mm,50*mm],repeatRows=1,hAlign='LEFT')
    table.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),NAVY),('ROWBACKGROUNDS',(0,1),(-1,-1),[colors.white,PALE]),('VALIGN',(0,0),(-1,-1),'TOP'),('TOPPADDING',(0,0),(-1,-1),5),('BOTTOMPADDING',(0,0),(-1,-1),5)]))
    story.append(table)
    needs_review = [q['qid'] for q in questions if q['mode']=='auto' and q['max']>0 and not close(q['score'],q['max'])]
    if needs_review:
        story.extend([section('Preguntas para repasar'),p(', '.join(needs_review)),p('Revisa el procedimiento y vuelve a resolver estos ejercicios. La puntuación por sí sola no identifica el error conceptual.','small')])
    manual_q = [q for q in questions if q['mode']=='manual']
    if manual_q:
        story.append(section('Corrección manual y comentarios'))
        for q in manual_q:
            story.extend([p(f"{q['qid']}  ·  {fmt(q['score'])} / {fmt(q['max'])}",'label'),
                          p(q['comment'] or 'Sin comentario adicional.')])
            if show_manual_answers:
                story.extend([p('Tu respuesta:', 'small'),p(q['answer'])])
            story.append(Spacer(1,6))
    code_q = [q for q in questions if q['mode']=='code']
    if code_q:
        story.append(section('Resultados de los tests de código'))
        states = {'PASS':'Superado','FAIL':'No superado','ERROR':'Error de ejecución','TIMEOUT':'Tiempo excedido','NOT_RUN':'No ejecutado'}
        for q in code_q:
            tests=q['tests']; passed=sum(t['status']=='PASS' for t in tests)
            policy='Todos obligatorios' if q['scoring']=='all' else 'Puntuación proporcional'
            story.extend([p(f"{q['qid']}  ·  {passed}/{len(tests)} tests superados  ·  {fmt(q['score'])}/{fmt(q['max'])} puntos",'label'),p(policy,'small')])
            for t in tests:
                label = as_text(t['test_name']) if show_test_names else f"Test {int(t['test_index'])}"
                story.append(p(f"{label}: {states[t['status']]}",'body'))
            story.append(Spacer(1,6))
    def footer(canvas, doc):
        canvas.saveState()
        w,h=A4; canvas.setStrokeColor(colors.HexColor('#CFDCE1')); canvas.line(18*mm,17*mm,w-18*mm,17*mm)
        canvas.setFont('FeedbackSans',8); canvas.setFillColor(GRAY)
        canvas.drawString(18*mm,12*mm,'Autograder  ·  Informe individual')
        canvas.drawRightString(w-18*mm,12*mm,f'Página {doc.page}')
        canvas.restoreState()
    doc=SimpleDocTemplate(str(path),pagesize=A4,leftMargin=18*mm,rightMargin=18*mm,topMargin=17*mm,bottomMargin=23*mm,title='Informe individual de evaluación',author='Autograder')
    doc.build(story,onFirstPage=footer,onLaterPages=footer)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path,help='Carpeta privada de la actividad o libro XLSX')
    parser.add_argument('--answer-key',type=Path,help='Por defecto answer_key.csv junto al Excel')
    parser.add_argument('--config',type=Path,help='Por defecto grading_config.py junto al answer key')
    parser.add_argument('--output',type=Path,help='Directorio vacío para los PDF (por defecto feedback/)')
    parser.add_argument('--show-test-names',action='store_true',help='Mostrar nombres de tests si son aptos para divulgar')
    parser.add_argument('--show-manual-answers',action='store_true',help='Incluir el texto de las respuestas manuales')
    args=parser.parse_args()
    try:
        workbook=args.source/'grading_workbook.xlsx' if args.source.is_dir() else args.source
        key=args.answer_key or workbook.parent/'answer_key.csv'
        config=args.config or key.parent/'grading_config.py'
        output=args.output or workbook.parent/'feedback'
        reports,skipped=read_results(workbook,key,config)
        for file,reason in skipped:
            print(f'OMITIDO {file}: {reason}',file=sys.stderr)
        if not reports:
            raise ValueError('No hay entregas con corrección completa y válida')
        filenames=[f"feedback_{filename_part(r['student_id'])}.pdf" for r in reports]
        if len(set(x.casefold() for x in filenames)) != len(filenames):
            raise ValueError('Colisión de nombres de archivo tras normalizar los NIA')
        if output.exists() and any(output.iterdir()):
            raise ValueError('El directorio de salida debe estar vacío para evitar mezclar informes antiguos')
        output.mkdir(parents=True,exist_ok=True)
        for report,name in zip(reports,filenames):
            path=output/name
            make_pdf(report,path,show_test_names=args.show_test_names,show_manual_answers=args.show_manual_answers)
        print(f'{len(reports)} informes generados en {output.resolve()}; {len(skipped)} omitidos')
        return 1 if skipped else 0
    except Exception as exc:
        print(f'ERROR: {exc}',file=sys.stderr)
        return 1


if __name__=='__main__':
    raise SystemExit(main())
