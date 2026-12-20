# EF · Elementos finitos sobre el libro de órdenes

1. Abre el bot con su lanzador habitual y selecciona una moneda en **Libro en vivo**. BTCUSDT puede seleccionarse manualmente.
2. En **EF**, pulsa **Iniciar EF**. El modelo usa WebSocket público cuando está sincronizado y admite el respaldo REST de Libro en vivo. REST comparte las capturas de 20 niveles por lado y el historial de ejecuciones que actualiza el bot, por lo que puede omitir cruces y ejecuciones entre capturas. Las estadísticas se muestran por separado para cada fuente. Requiere 30 s continuos de libro y al menos 30 velas de un minuto cerradas para estimar la volatilidad.
3. Consulta **Fórmulas** en la pestaña. La tabla compara EF con paredes, EF sin paredes y el precio inicial. Los tres se miden con el mismo punto medio del mejor bid y ask en la primera captura a partir de los 300 s, con una tolerancia de 2,5 s. Se evalúa un ciclo a la vez. Ante un salto de datos o desconexión se descarta el ciclo pendiente y se vuelve a reunir contexto.

EF usa NumPy y SciPy. En Windows, si el bot se abre con `py -3`, instala ambos con `py -3 -m pip install numpy scipy`. Usa el mismo intérprete que ejecuta el bot. EF muestra un aviso cuando las dependencias faltan. La pestaña utiliza datos públicos y no envía órdenes.

## Malla y evolución de la presión

El espacio de precios (x=(p-p_{mathrm{origen}})/delta) se mide en ticks. El dominio se extiende al menos 100 ticks por lado y se amplía con la volatilidad de 300 s. El extremo inferior respeta el precio positivo. Se usan elementos lineales, masa concentrada (M), rigidez (K) y flujo nulo en los extremos.

En cada nodo ocupado, la condición inicial es (u_0=sQ/(Q+Q_{mathrm{med}})), donde (s=+1) para bid y (-1) para ask. (Q_{mathrm{med}}) es la mediana de la cantidad visible del lado correspondiente. (F) es el volumen ejecutado firmado por nodo durante los últimos 15 s, normalizado con las medianas de profundidad y acotado con tanh. (R) mide el cambio neto de cantidad visible en 30 s, dentro de la cobertura común de las dos capturas. Incluye niveles añadidos y retirados y no atribuye cada cambio a una ejecución o cancelación.

```text
M U′ + (K + M/45) U = M [0,08 F exp(−t/8) + 0,02 R exp(−t/20)]
K = suma sobre elementos de ∫ 0,12 φ′ᵢ φ′ⱼ dx
v(t) = 0,5 σ media_ponderada(U) + 0,2 impulso_30s exp(−t/30)
```

La media de presión usa pesos proporcionales a `exp(−|x|/5)`. El impulso es el cambio observado del punto medio en ticks por segundo, acotado a ±σ. σ se obtiene de retornos logarítmicos de velas de un minuto cerradas antes del ciclo y se expresa en ticks por raíz de segundo.

## Paredes y proyección del precio

Se buscan las ocho paredes de mayor fuerza entre los niveles visibles dentro de la malla, con (Q geq 3Q_{mathrm{med}}) y (Wgeq1). La edad cuenta desde la primera captura consecutiva en la que el nivel supera tres veces la mediana actual, dentro de la ventana observada.

```text
W = (Q / Q_med) (1 − exp(−edad/15))
A = volumen agresor contra el lado de la pared / Q
g(t) = min(1, 2 logística[min(A,5) exp(−t/15) − 0,35 min(W,10) exp(−t/90)])
```

El volumen agresor se suma a ±2 ticks de la pared durante los últimos 15 s. En cada frontera de pared, (g) multiplica únicamente el flujo hacia el nivel desde el lado por el que se aproxima el precio. Así se reduce el paso directo y queda probabilidad disponible para permanecer en la zona o desplazarse en sentido contrario. En EF sin paredes se usa (g=1).

La masa de probabilidad parte del precio inicial, repartida entre los nodos adyacentes. Avanza con difusión (sigma^2/2) y transporte a favor de (v). Euler implícito resuelve los sistemas tridiagonales y conserva la masa. El pronóstico es (sum_i p_i,pi_i(300)). La deformación es el pronóstico menos el precio inicial. Las probabilidades por pared indican terminar más allá del nivel o a dos ticks de distancia. Las columnas de ejecución y cruce registran, por separado, ejecuciones agresivas observadas en ese precio y cruces del punto medio durante el ciclo.

## Evaluación

El error es `100 × |pronóstico − observado| / observado`. La sensibilidad de paso es `|precio con paso de 1 s − precio con paso de 0,5 s|`. Es una comparación temporal numérica, distinta del error de predicción. Los coeficientes del modelo son provisionales y las probabilidades aún no están calibradas estadísticamente. Las estadísticas se mantienen en la sesión por símbolo.
