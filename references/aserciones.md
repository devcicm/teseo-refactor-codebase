# Aserciones: contrato, blindaje y evidencia

Una aserción es una frase en el código que puede fallar. En un refactor importa
por tres razones: puede ser contrato, puede ser lo único que avisa de un caso
que todavía no conoces, y puede estar apagada sin que lo sepas.

## 1. Tres clases, tres tratos

| Clase | Qué es | En el refactor |
|---|---|---|
| **De contrato** | Alcanzable desde una entrada externa: valida lo que llega y responde con error | Es C(P). Tipo de error, mensaje, código y su orden respecto a los efectos se congelan como cualquier otra salida (`paridad.md`, regla 4) |
| **De invariante** | Documenta un supuesto interno que «no puede ocurrir» | Ni se quita ni se refuerza en un refactor puro. Quitarla cambia qué pasa en un estado que creías imposible; añadir una nueva es un cambio de comportamiento |
| **De test** | Vive en la suite del proyecto | Es parte del arnés del baseline: no se edita para que un cambio pase |

## 2. Reglas

1. **Quitar una aserción nunca es refactor puro**, aunque creas que no dispara:
   no se demuestra que un estado es imposible desde los tests. Si estorba, va a
   `BUGS-DETECTADOS.md` con su evidencia.
2. **Moverla cambia el cuándo.** Adelantarla puede hacer que falle antes de un
   efecto observable (un log, una escritura); retrasarla, después. Es un cambio
   de orden visible.
3. **`assert` y `raise` no son intercambiables.** Convertir una en otra cambia
   el tipo de excepción y, en los lenguajes que las dejan apagar, si existe en
   producción.
4. **Una aserción con efectos es un bug.** `assert cola.pop()` pierde la
   llamada cuando Python corre con `-O`. Va a bugs, no al refactor.
5. **No usar `assert` para lógica nueva**, por el mismo motivo.
6. **El blindaje que protege un caso desconocido es un invariante**: se conserva
   y se documenta como decisión (criterio N-04).

## 3. Que estén encendidas es parte de E(P)

En varios lenguajes las aserciones se apagan sin tocar el código. Dos árboles
idénticos se comportan distinto:

| Lenguaje | Qué las apaga |
|---|---|
| Python | `PYTHONOPTIMIZE`, `-O`, `-OO`: la sentencia `assert` desaparece |
| C, C++ | `NDEBUG`: se compilan fuera |
| Java | Apagadas por defecto; `-ea` las enciende, `-da` las vuelve a apagar |
| Rust | `debug_assert!` no existe en compilación de publicación |
| C# | `Debug.Assert` desaparece en compilación de publicación |
| PHP | `zend.assertions` puede anularlas |
| JS / TS | Depende de la biblioteca: algunas lanzan, otras no hacen nada |

Regla: si `scripts/discover.py` encuentra aserciones (sección `assertions` del
informe), la dimensión **ASSERTION_LIVENESS** entra en E(P) con evidencia,
baseline y forma de detectar deriva, como cualquier otra
(`entorno-operacional.md`). Un golden master capturado con las aserciones
encendidas no dice nada de un despliegue con `-O`.

## 4. Cómo se verifican

«Los tests pasan» no basta: hay que observar las aserciones.

1. **Como contrato** (`exact`): la salida de error de cada flujo que dispara una
   aserción de contrato.
2. **Como contador** (`exact`, entero): aserciones que fallan en cada flujo
   dorado. Normalmente `0`, y tiene que ser el mismo `0` antes y después.
3. **Como señal de vida**: un flujo que haga fallar una aserción a propósito
   demuestra que siguen encendidas en el entorno de prueba. Si no falla, están
   apagadas y el punto anterior no mide nada.

```json
{
  "version": "teseo-invariants-v2.5",
  "invariants": [
    {"id": "orden_invalida.error", "comparator": "exact"},
    {"id": "orden_invalida.assertion_failures", "comparator": "exact"},
    {"id": "sonda_asercion.fallas", "comparator": "exact"}
  ]
}
```

`verify_invariants.py` es estricto con los tipos: `0` y `0.0` son observaciones
distintas, así que los contadores se producen como enteros.

## 5. Lo que ya había y lo que faltaba

- Ya existía: `fundamentos.md` §3 pide escribir los invariantes que una pieza
  supone antes de reemplazarla; `paridad.md` regla 4 congela los errores.
- Faltaba: la skill no mencionaba las aserciones, el descubrimiento no las
  contaba, y la deriva de «encendidas o apagadas» no era una dimensión de E(P).

## 6. Límites

- El inventario de `discover.py` es textual: cuenta también comentarios y
  cadenas. Es candidato, no hallazgo.
- El catálogo de 77 criterios no tiene uno de aserciones; no se añadió.
