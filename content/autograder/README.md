# Entorno de actividades y evaluación en Jupyter

Este entorno permite crear actividades interactivas en notebooks de Jupyter sin que el alumnado tenga que trabajar directamente con un sistema de corrección. La arquitectura se divide en dos componentes:

- `widgets.py`: módulo que se distribuye con los notebooks y se encarga de mostrar widgets, registrar las respuestas y exportarlas a un CSV.
- `evaluate_submissions.py`: script privado del profesorado que corrige los CSV entregados y genera un único libro Excel con resultados automáticos, revisión manual, tests de código y estadísticas.

El flujo general es:

```text
Notebook del estudiante
        │
        │  widgets.py
        ▼
CSV de respuestas
        │
        │  entrega
        ▼
evaluate_submissions.py + answer_key.csv
        + grading_config.py
        │
        ▼
grading_workbook.xlsx
```

---

# Índice

1. [Archivos del entorno](#1-archivos-del-entorno)
2. [Instalación](#2-instalación)
3. [Uso de `widgets.py`](#3-uso-de-widgetspy)
   - [Metadatos](#31-metadatos-de-la-entrega)
   - [Preguntas numéricas](#32-preguntas-numéricas)
   - [Selección simple](#33-selección-simple)
   - [Selección múltiple](#34-selección-múltiple)
   - [Respuesta abierta](#35-respuesta-abierta)
   - [Respuesta de código](#36-respuesta-de-código)
   - [Actividades gráficas y `set_answer`](#37-actividades-gráficas-o-widgets-personalizados)
   - [Ejemplo completo: ajustar la amplitud de un seno](#38-ejemplo-completo-ajustar-la-amplitud-de-un-seno)
4. [Comprobar y exportar respuestas](#4-comprobar-y-exportar-las-respuestas)
5. [Crear la plantilla privada de respuestas](#5-crear-la-plantilla-privada-de-respuestas)
6. [Configuración privada de la corrección](#6-configuración-privada-de-la-corrección)
7. [Corrección de preguntas de código](#7-corrección-de-preguntas-de-código)
8. [Ejecutar la evaluación](#8-ejecutar-la-evaluación)
9. [Libro Excel generado](#9-libro-excel-generado)
10. [Flujo completo recomendado](#10-flujo-completo-recomendado)
11. [Google Colab](#11-google-colab)
12. [Dependencias principales](#12-dependencias-principales)
13. [Compatibilidad](#13-compatibilidad)
14. [Resumen de la arquitectura](#14-resumen-de-la-arquitectura)
15. [Informes individuales de feedback](#15-informes-individuales-de-feedback)

---

# 1. Archivos del entorno

Una organización sencilla del proyecto es:

```text
proyecto/
├── widgets.py
├── evaluate_submissions.py       # Evaluador genérico
├── generate_feedback.py          # Informes individuales PDF
├── autograder-env.yml
├── README.md
└── activities/
    ├── tema_1/
    │   ├── tema_1.ipynb
    │   └── private/              # No distribuir al alumnado
    │       ├── answer_key.csv
    │       ├── grading_config.py
    │       ├── submissions/
    │       └── grading_workbook.xlsx
    └── tema_2/
        ├── tema_2.ipynb
        └── private/
            ├── answer_key.csv
            ├── grading_config.py
            └── submissions/
```

`widgets.py` puede distribuirse al alumnado. El contenido de `private/` debe mantenerse fuera del material público. Cada actividad tiene su propia configuración de corrección y su propia plantilla de respuestas. El evaluador es común a todas las actividades.

---

# 2. Instalación

## Opción recomendada: Conda / Miniconda

Desde la carpeta que contiene `autograder-env.yml`:

```bash
conda env create -f autograder-env.yml
```

Después:

```bash
conda activate autograder
```

Para abrir JupyterLab:

```bash
jupyter lab
```

Si se modifica posteriormente `autograder-env.yml`, el entorno puede actualizarse con:

```bash
conda env update -f autograder-env.yml --prune
```

También puede utilizarse `mamba`:

```bash
mamba env create -f autograder-env.yml
```

## Registrar el kernel en Jupyter

Normalmente no es imprescindible si Jupyter se ejecuta desde el entorno activado, pero puede resultar útil:

```bash
python -m ipykernel install --user \
    --name autograder \
    --display-name "Python (Autograder)"
```

---

# 3. Uso de `widgets.py`

El notebook del estudiante importa únicamente las funciones necesarias.

Por ejemplo:

```python
from widgets import (
    metadata_widget,
    numeric_group,
    radio_group,
    checkbox_group,
    manual_text_widget,
    code_text_widget,
    set_answer,
    answer_status,
    export_answers,
)
```

Todos los widgets escriben sus respuestas en un registro interno de `widgets.py`. No es necesario utilizar `globals()` ni mantener variables de respuesta manualmente.

---

## 3.1. Metadatos de la entrega

Es recomendable colocar un widget de metadatos al principio del notebook:

```python
metadata_widget(
    assignment_id="tema_1",
    assignment_version="1.0",
    fields=[
        ("student_id", "NIA", True),
        ("student_name", "Nombre y apellidos", True),
        ("group", "Grupo", False),
    ],
)
```

Los elementos de `fields` tienen la forma:

```python
("clave", "Etiqueta visible", obligatorio)
```

`assignment_id` identifica la actividad y `assignment_version` permite comprobar durante la evaluación que el CSV pertenece a la versión correcta del notebook.

---

## 3.2. Preguntas numéricas

```python
numeric_group(
    "q1",
    ["a) E1 =", "b) E2 =", "c) E3 ="],
)
```

El alumnado puede introducir números o expresiones numéricas sencillas, por ejemplo:

```text
3.5
1/2
2*pi
pi/4
2^3
```

---

## 3.3. Selección simple

```python
radio_group(
    "q2",
    ["Selecciona la propiedad correcta:"],
    [
        ("Lineal", "LINEAR"),
        ("No lineal", "NONLINEAR"),
    ],
)
```

El primer elemento de cada opción es el texto visible y el segundo es el valor que se guarda.

---

## 3.4. Selección múltiple

```python
checkbox_group(
    "q3",
    ["Selecciona todas las propiedades que se cumplen:"],
    [
        ("Lineal", "LINEAR"),
        ("Causal", "CAUSAL"),
        ("Estable", "STABLE"),
        ("Invariante en el tiempo", "TI"),
    ],
)
```

Por defecto, cada grupo debe tener al menos una opción seleccionada para considerarse completo.

Si una respuesta vacía es válida:

```python
checkbox_group(
    "q3",
    items,
    options,
    require_selection=False,
)
```

---

## 3.5. Respuesta abierta

```python
manual_text_widget(
    "q4",
    placeholder="Justifica brevemente tu respuesta...",
)
```

Las preguntas de tipo `manual_text` se envían automáticamente a la hoja de corrección manual del fichero Excel.

---

## 3.6. Respuesta de código

```python
code_text_widget(
    "q5",
    placeholder="Escribe aquí tu función...",
)
```

El código **no se ejecuta en el notebook mediante `widgets.py`**. Se guarda como texto en el CSV y, si se configuran tests privados, se evalúa posteriormente con `evaluate_submissions.py`.

---

## 3.7. Actividades gráficas o widgets personalizados

Para una actividad construida con sliders, botones, gráficos o cualquier otro widget, puede registrarse directamente el estado que constituya la respuesta:

```python
set_answer(
    "q6",
    {
        "amplitude": A,
        "frequency": omega,
        "phase": phi,
    },
    question_type="parameters",
)
```

Normalmente `set_answer()` se llama desde la función que actualiza el gráfico o desde un botón de confirmación.

También puede indicarse que la respuesta todavía no está completa:

```python
set_answer(
    "q6",
    current_values,
    question_type="parameters",
    complete=False,
)
```

---

## 3.8. Ejemplo completo: ajustar la amplitud de un seno

El siguiente ejemplo muestra una señal de referencia y permite al estudiante modificar la amplitud de otra senoide mediante un slider. La respuesta se registra solo cuando el estudiante pulsa `Save answer`.

```python
import numpy as np
import matplotlib.pyplot as plt
import ipywidgets as widgets

from IPython.display import display
from widgets import set_answer
```

```python
# Time axis
t = np.linspace(0, 2, 500)

# Reference signal
A_ref = 2.3
x_ref = A_ref * np.sin(2*np.pi*t)

# Student control
amplitude = widgets.FloatSlider(
    value=1.0,
    min=0.0,
    max=4.0,
    step=0.1,
    description="Amplitude:",
    continuous_update=True,
)

save_button = widgets.Button(
    description="Save answer",
    button_style="primary",
)

message = widgets.HTML()
output = widgets.Output()
```

```python
def update_plot(change=None):
    A = amplitude.value
    x = A * np.sin(2*np.pi*t)

    with output:
        output.clear_output(wait=True)

        plt.figure(figsize=(8, 4))
        plt.plot(
            t,
            x_ref,
            "--",
            label="Reference signal",
        )
        plt.plot(
            t,
            x,
            label="Your signal",
        )

        plt.xlabel("Time $t$")
        plt.ylabel("$x(t)$")
        plt.grid(True)
        plt.legend()
        plt.show()
```

```python
def save_answer(button):
    set_answer(
        "q6",
        {
            "amplitude": amplitude.value
        },
        question_type="parameters",
        complete=True,
    )

    message.value = (
        "<span style='color:green'>"
        f"Answer saved: A = {amplitude.value:.2f}"
        "</span>"
    )
```

```python
amplitude.observe(update_plot, names="value")
save_button.on_click(save_answer)

update_plot()

display(
    widgets.VBox([
        amplitude,
        output,
        save_button,
        message,
    ])
)
```

Cuando el estudiante pulsa `Save answer`, se almacena una respuesta equivalente a:

```python
{
    "q6": {
        "amplitude": 2.3
    }
}
```

y `export_answers()` la serializa en el CSV como:

```json
{"amplitude": 2.3}
```

El profesor puede corregir esta actividad mediante tolerancia numérica:

```python
QUESTION_CONFIG = {
    "q6": {
        "points": 1,
        "atol": 0.1,
    }
}
```

El mismo patrón puede ampliarse fácilmente a varios parámetros:

```python
set_answer(
    "q7",
    {
        "amplitude": amplitude.value,
        "frequency": frequency.value,
        "phase": phase.value,
    },
    question_type="parameters",
)
```

por ejemplo para reconstruir visualmente una señal

\[
x(t)=A\sin(\omega t+\phi).
\]

---

# 4. Comprobar y exportar las respuestas

Antes de exportar puede mostrarse el estado de las preguntas:

```python
answer_status()
```

Al final del notebook:

```python
export_answers(
    require_complete=True,
    download=True,
)
```

`require_complete=True` impide exportar si queda alguna pregunta incompleta.

`download=True` inicia la descarga automáticamente cuando el notebook se ejecuta en Google Colab.

Si no se indica un nombre, se genera automáticamente uno similar a:

```text
tema_1_123456_respuestas.csv
```

También puede especificarse:

```python
export_answers(
    "mis_respuestas.csv",
    require_complete=True,
)
```

---

# 5. Crear la plantilla privada de respuestas

El profesorado utiliza **el mismo notebook** que el alumnado.

Se rellenan correctamente todas las preguntas y al final se ejecuta:

```python
export_answers(
    "answer_key_tema_1.csv",
    require_complete=True,
)
```

Este archivo se mantiene privado y se utiliza como plantilla de corrección.

---

# 6. Configuración privada de la corrección

La configuración se realiza en `QUESTION_CONFIG`, dentro del archivo independiente `grading_config.py`. Copia la plantilla al directorio privado de cada actividad, junto a `answer_key.csv`. No necesitas modificar `evaluate_submissions.py` ni importar funciones de este desde la configuración. Los valores globales `DEFAULT_POINTS`, `DEFAULT_RTOL`, `DEFAULT_ATOL`, `DEFAULT_CODE_TEST_SCORING` y `DEFAULT_MANUAL_TYPES` también se pueden ajustar en ese archivo.

El evaluador comprueba antes de corregir que los identificadores configurados existan en `answer_key.csv` y que las preguntas de código de corrección automática tengan tests válidos. Si falta un fichero de configuración, se detiene en lugar de aplicar una configuración distinta por error.

Si una pregunta no aparece en `QUESTION_CONFIG`:

- vale `1` punto;
- las respuestas convencionales se corrigen automáticamente contra el `answer_key`;
- las preguntas `manual_text` se envían a corrección manual;
- las preguntas `code` se tratan como preguntas de código.

Ejemplo:

```python
QUESTION_CONFIG = {
    "q1": {
        "points": 2,
        "rtol": 1e-4,
        "atol": 1e-8,
    },

    "q3": {
        "points": 3,
        "partial_credit": True,
    },

    "q4": {
        "points": 2,
        "mode": "manual",
    },
}
```

## 6.1. Tolerancia numérica

Las respuestas numéricas se comparan utilizando `numpy.isclose`.

Los valores por defecto son:

```python
DEFAULT_RTOL = 1e-5
DEFAULT_ATOL = 1e-8
```

Pueden modificarse por pregunta.

## 6.2. Crédito parcial

Para listas, diccionarios o preguntas con varios apartados:

```python
"q3": {
    "points": 3,
    "partial_credit": True,
}
```

La puntuación se calcula a partir de los componentes de nivel superior correctos.

## 6.3. Escala de calificación y nota mínima para aprobar

En `grading_config.py` puedes establecer una escala de calificación independiente de los puntos de los ejercicios. Los valores por defecto conservan el comportamiento anterior:

```python
GRADE_MIN = 0
GRADE_MAX = 10
PASS_MARK = 5
```

Por ejemplo, para calificar sobre 20 y exigir un 12:

```python
GRADE_MIN = 0
GRADE_MAX = 20
PASS_MARK = 12
```

También se admiten escalas con mínimo distinto de cero (por ejemplo, de 1 a 7). La nota se calcula como `GRADE_MIN + (GRADE_MAX - GRADE_MIN) * final_score / max_score`. El umbral es inclusivo: una nota igual a `PASS_MARK` aprueba. Si se omite `PASS_MARK` o se establece en `None`, se utiliza el punto medio de la escala. Los archivos antiguos sin estos parámetros conservan 0–10 y 5 como mínimo para aprobar.

La escala no altera los puntos por pregunta, los puntos máximos ni el porcentaje de puntos obtenidos. La comparación para aprobar utiliza la nota calculada, no su representación redondeada en pantalla. El evaluador valida que el máximo sea mayor que el mínimo y que el umbral se encuentre dentro de la escala.

El Excel almacena estos parámetros en `summary` y los utiliza en `grade`, `pass_status`, las estadísticas y el histograma. Los PDF emplean la misma escala y comprueban que coincida con la configuración del Excel. Define estos parámetros antes de evaluar; no sobrescribas un libro con correcciones manuales ya realizadas sin guardarlas.

---

# 7. Corrección de preguntas de código

Los tests se escriben de forma privada dentro de `QUESTION_CONFIG` en `grading_config.py`. Si una pregunta de código no tiene tests, debes definirlos o configurar `mode="manual"`.

```python
"q12": {
    "points": 3,
    "mode": "code",
    "timeout": 3,
    "test_scoring": "all",

    "tests": [
        {
            "name": "DC gain",
            "code": "assert np.isclose(H(0), 1.0)",
        },
        {
            "name": "Value at t=1",
            "code": "assert np.isclose(H(1), 0.5)",
        },
        {
            "name": "Value at t=2",
            "code": "assert np.isclose(H(2), 1/3)",
        },
    ],
}
```

También pueden usarse tests sin nombre:

```python
"tests": [
    "assert np.isclose(H(0), 1.0)",
    "assert np.isclose(H(1), 0.5)",
]
```

## 7.1. Todos los tests obligatorios

```python
"test_scoring": "all"
```

Si la pregunta vale 3 puntos:

| Tests superados | Nota |
|---|---:|
| 3/3 | 3 |
| 2/3 | 0 |
| 1/3 | 0 |
| 0/3 | 0 |

## 7.2. Nota proporcional

```python
"test_scoring": "proportional"
```

| Tests superados | Nota |
|---|---:|
| 3/3 | 3 |
| 2/3 | 2 |
| 1/3 | 1 |
| 0/3 | 0 |

Cada test tiene actualmente el mismo peso.

## 7.3. Timeout

```python
"timeout": 3
```

Los estados posibles son:

```text
PASS
FAIL
ERROR
TIMEOUT
NOT_RUN
NO_TESTS
```

### Advertencia sobre seguridad

La ejecución en un subproceso y el timeout evitan que errores ordinarios o bucles infinitos bloqueen el corrector, pero **no constituyen un sandbox de seguridad**.

---

# 8. Ejecutar la evaluación

Con la estructura propuesta, basta con indicar la carpeta privada de la actividad:

```bash
python evaluate_submissions.py activities/tema_1/private
```

El evaluador buscará en ella `answer_key.csv`, `grading_config.py` y el directorio `submissions/`. Generará `grading_workbook.xlsx` en esa misma carpeta.

También se admite indicar por separado las rutas de las entregas y de la plantilla:

```bash
python evaluate_submissions.py submissions answer_keys/answer_key_tema_1.csv
```

En este caso buscará `grading_config.py` junto a la plantilla y guardará por defecto el Excel en el directorio de trabajo. Para seleccionar explícitamente otra configuración o ruta de salida:

```bash
python evaluate_submissions.py submissions answer_keys/answer_key_tema_1.csv --config configs/tema_1.py --output results/tema_1_grades.xlsx
```

Los comandos en una sola línea también funcionan en PowerShell. La opción `--pattern "tema_1_*_respuestas.csv"` permite seleccionar únicamente los CSV que coincidan con ese patrón.

Utiliza exclusivamente configuraciones Python de confianza, creadas por el profesorado: el evaluador ejecuta el archivo de configuración para cargarlo. No debe cargarse una configuración entregada por un estudiante.

---

# 9. Libro Excel generado

## `grades`

Una fila por estudiante, con metadatos, puntuación por pregunta, resultados automáticos, nota final, porcentaje y avisos.

Las preguntas manuales están enlazadas mediante fórmulas con `manual_grading`. Una puntuación manual sin introducir permanece vacía (no se interpreta como cero). `final_score` (puntos), `percentage` (porcentaje de puntos) y `grade` (nota en la escala configurada) se muestran únicamente cuando todas las notas manuales son válidas.

`pass_status` muestra `PASS` o `FAIL` únicamente para notas definitivas, utilizando `PASS_MARK`. En la escala 0–10 se conserva además `grade_10` como alias compatible con versiones anteriores.

La columna `status` conserva el estado de la corrección automática (`GRADED` o `ERROR`), mientras que `grading_status` refleja el estado dinámico de la evaluación completa:

| Estado | Significado |
|---|---|
| `COMPLETE` | Todas las puntuaciones están disponibles. |
| `PENDING` | Faltan puntuaciones manuales. |
| `INVALID` | Alguna puntuación manual introducida no es válida. |
| `ERROR` | La entrega no ha podido evaluarse (p. ej., NIA duplicado). |

`manual_pending_count` y `manual_pending_points` se actualizan automáticamente con el número de preguntas manuales aún sin nota válida y su puntuación máxima acumulada. `manual_score` muestra la suma de las puntuaciones manuales válidas introducidas hasta el momento.

El identificador `student_id` es obligatorio. Si varias entregas válidas tienen el mismo identificador (ignorando espacios exteriores y mayúsculas/minúsculas), todas se marcan como `ERROR` y se excluyen de la corrección hasta que el profesor seleccione el archivo que debe evaluarse. No se elige automáticamente la entrega más reciente. El comando devuelve código de salida 1 si existen errores de entregas, aunque se genere el Excel de las restantes.

**Importante:** por defecto no se sobrescribe un Excel existente, para evitar perder notas y comentarios manuales. Usa `--output` con otro nombre, o `--overwrite` si deseas reemplazarlo deliberadamente (se perderá la corrección manual anterior).

## `manual_grading`

Contiene únicamente las respuestas que requieren revisión manual.

Solo es necesario rellenar:

- `manual_score`
- `comment` (opcional)

`manual_score` tiene validación:

```text
0 <= manual_score <= max_points
```

La validación de Excel utiliza un aviso de bloqueo para entradas fuera de rango. Si se pega una nota inválida eludiendo la validación, `manual_status` pasa a `INVALID` y la nota definitiva queda vacía. Una nota de cero es válida y distinta de una respuesta sin corregir. Introduce valores numéricos literales, no fórmulas.

Las celdas amarillas de `manual_score` y `comment` son editables. Las demás están protegidas sin contraseña; se permite seleccionar celdas y filtrar filas, pero no ordenar ni insertar/eliminar filas, para conservar los enlaces entre hojas.

## `code_tests`

Aparece **solo si existen preguntas de código**.

Contiene una fila por:

```text
estudiante × pregunta × test
```

e incluye nombre del test, código, resultado, número de tests superados, estrategia de puntuación y diagnóstico.

## `summary`

Incluye:

- número de estudiantes;
- entregas corregidas;
- errores;
- respuestas manuales;
- media;
- desviación estándar;
- mediana;
- máximo;
- mínimo;
- porcentaje de aprobados;
- distribución de notas.

También contiene un gráfico de barras de la distribución de notas normalizadas en la escala configurada (por defecto 0–10). Las medias finales, desviaciones estándar poblacionales, mediana, extremos, aprobados/suspensos y el histograma solo incluyen notas definitivas (`COMPLETE`). Las notas cero sí cuentan; las pendientes, inválidas y las entregas con error no. Si todavía no hay notas definitivas, las estadísticas descriptivas y la tasa de aprobado permanecen vacías. El histograma utiliza diez intervalos de igual anchura entre `GRADE_MIN` y `GRADE_MAX`, sin solapamientos y con el máximo incluido en el último intervalo. Por defecto: [0,1), [1,2), …, [9,10]. El recuento de aprobados utiliza `PASS_MARK`. Se muestran también los recuentos de entregas pendientes e inválidas y las respuestas manuales restantes. La media automática es independiente y utiliza todas las entregas válidas.

---

# 10. Flujo completo recomendado

## Preparación por el profesor

1. Crear el notebook.
2. Añadir `metadata_widget`.
3. Añadir las preguntas y actividades.
4. Completar el notebook con las respuestas correctas.
5. Exportar `answer_key.csv`.
6. Configurar puntuaciones, tolerancias, preguntas manuales y tests privados en `grading_config.py`.

## Trabajo del estudiante

1. Abrir el notebook.
2. Ejecutar las celdas.
3. Rellenar sus datos.
4. Resolver las actividades.
5. Comprobar `answer_status()`.
6. Ejecutar `export_answers(...)`.
7. Entregar el CSV.

## Corrección

1. Colocar todos los CSV en `submissions/`.
2. Ejecutar `python evaluate_submissions.py activities/tema_1/private`.
3. Abrir `grading_workbook.xlsx`.
4. Revisar `code_tests` si existe.
5. Introducir las puntuaciones manuales.
6. Consultar las notas finales en `grades`.
7. Consultar las estadísticas en `summary`.

---

# 11. Google Colab

`widgets.py` puede utilizarse en Google Colab.

El archivo debe estar disponible en el directorio de trabajo del notebook:

```python
from widgets import metadata_widget, numeric_group, export_answers
```

Al finalizar:

```python
export_answers(
    require_complete=True,
    download=True,
)
```

`evaluate_submissions.py` está pensado principalmente para ejecutarse en el entorno privado del profesor.

---

# 12. Dependencias principales

`widgets.py` utiliza:

- Python
- NumPy
- pandas
- ipywidgets
- IPython / Jupyter

`evaluate_submissions.py` utiliza:

- Python
- NumPy
- pandas
- openpyxl

`autograder-env.yml` incluye además:

- Matplotlib
- SciPy
- SymPy
- JupyterLab
- Notebook
- ipykernel

---

# 13. Compatibilidad

Se recomienda utilizar una versión reciente de Excel o LibreOffice para abrir `grading_workbook.xlsx`.

Las hojas contienen fórmulas enlazadas y estadísticas que se recalculan al abrir y editar el libro. Se utilizan funciones clásicas de Excel (`COUNTIFS`, `STDEVP`, `MEDIAN`, etc.), sin depender de `FILTER` ni de matrices dinámicas. No es necesario instalar bibliotecas adicionales para estas mejoras.

---

# 14. Resumen de la arquitectura

```text
                 MATERIAL PÚBLICO
┌─────────────────────────────────────────────┐
│ Notebook                                   │
│   + widgets.py                             │
│                                             │
│ metadata → actividades → respuestas → CSV  │
└──────────────────────┬──────────────────────┘
                       │
                       │ entrega
                       ▼
                 MATERIAL PRIVADO
┌─────────────────────────────────────────────┐
│ answer_key.csv                             │
│ evaluate_submissions.py                    │
│ grading_config.py + tests privados         │
└──────────────────────┬──────────────────────┘
                       │
                       ▼
             grading_workbook.xlsx
       ┌───────────────┼───────────────┐
       ▼               ▼               ▼
    grades      manual_grading     code_tests
       │
       ▼
     summary
```

La separación entre el notebook y la lógica de corrección permite utilizar una única versión pública de cada actividad y mantener privadas tanto las soluciones como los criterios de evaluación.


---

# 15. Informes individuales de feedback

Después de completar la corrección manual, guardar y cerrar `grading_workbook.xlsx`, se puede generar un PDF por estudiante con el script privado `generate_feedback.py`. Instala la dependencia adicional con `conda env update -f autograder-env.yml --prune`.

```bash
python generate_feedback.py activities/tema_1/private
```

El script localiza el Excel, `answer_key.csv` y `grading_config.py` de la actividad y crea `feedback/feedback_<student_id>.pdf`. Utiliza exactamente la misma plantilla y configuración que se emplearon para evaluar. También admite rutas explícitas:

```bash
python generate_feedback.py results/tema_1_grades.xlsx --answer-key answer_keys/answer_key_tema_1.csv --config configs/tema_1.py --output results/feedback_tema_1
```

Cada informe contiene la nota en la escala configurada, el umbral de aprobado y el resultado (aprobado/suspenso), los puntos obtenidos y máximos, el porcentaje, la puntuación por pregunta, las preguntas automáticas que conviene repasar, los comentarios manuales y los resultados de cada test de código. Por defecto muestra los números de test, no su código, nombres ni diagnósticos internos. `--show-test-names` permite mostrar nombres aptos para divulgar; `--show-manual-answers` incluye las respuestas abiertas originales. No se divulgan las soluciones.

El script lee las puntuaciones automáticas y las notas manuales guardadas, verifica sus límites y calcula la nota final sin depender de las fórmulas almacenadas en caché ni volver a ejecutar código. Una nota manual vacía no equivale a cero. Las entregas con notas pendientes, errores, identificadores duplicados o incoherencias se omiten y se notifican en la terminal (código de salida 1 si hay omisiones). El directorio de salida debe estar vacío; para regenerar informes utiliza otro directorio.

Los PDF son individuales y contienen datos personales: mantenlos privados y entrega a cada estudiante únicamente su fichero, por ejemplo a través del Campus Virtual. El script no realiza envíos ni importa notas en Moodle.
