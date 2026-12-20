# Libro en vivo

En Libro en vivo, escribe la moneda (por ejemplo, ETH o ETHUSDT) y pulsa
Usar moneda. El bot verifica que el contrato perpetuo USDT esté activo en
Binance. Automático · Similares a LTC vuelve a seleccionar una candidata
del escáner. Cambiar de moneda cancela los ciclos abiertos de la anterior
y reinicia la vista. Las fórmulas se conservan por símbolo, horizonte y
fuente. El CSV conserva los ciclos de la sesión con su columna símbolo.


La columna Evaluación distingue Toque, Al vencimiento y Descartado.
Para comprobar el precio al final de cada plazo en Libro en vivo,
desmarca Cerrar al tocar el objetivo. Cambiar el modo reinicia los ciclos
en curso. El Laboratorio evalúa al vencimiento en ambos modos.

Cada horizonte es un plazo máximo. Si una operación WebSocket alcanza o
cruza el precio pronosticado en la dirección prevista, el ciclo se cierra
con el precio observado y se abre otro con los siguientes datos del libro.
Por REST se usa el punto medio bid/ask, muestreado aproximadamente cada
segundo. Un cruce entre capturas REST puede pasar inadvertido. Si el
pronóstico es igual al precio inicial, se evalúa al vencimiento.
El CSV indica Objetivo alcanzado antes del plazo y el tiempo real.
Estos cierres se registran con su error, pero se excluyen de los ajustes y
de las estadísticas a plazo fijo para evitar sesgo por cierre selectivo.

La pestaña elige una sola moneda: el primer candidato vigente que aparece
en Similares a LTC, según el avance en ATR y el filtro de dirección.
La mantiene hasta que se cierre la aplicación, aunque cambie el ranking.
Pausar todos y Reanudar todos conservan la moneda y sus datos. Pausar interrumpe el flujo. Si hay una solicitud ya en curso, puede terminar
antes de que empiece la conexión siguiente. El entrenamiento usa datos públicos
de Binance Futures USD-M y no envía órdenes.

La tabla reúne los horizontes de 300, 180, 120, 60, 30, 15, 10 y 5 segundos en orden descendente.
Cada horizonte tiene dos filas. Anterior muestra el último ciclo cerrado, con su pronóstico original,
fuente y hora UTC de inicio. Si se descartó, indica Descartado y deja
puesto el pronóstico original. Si se evaluó, muestra el precio y el error.
La hora de inicio coincide con la columna instante UTC del CSV.
En curso muestra el nuevo pronóstico y su cuenta regresiva mientras
espera evaluación. Seleccionar cualquiera de las dos filas del
horizonte muestra su libro, estadísticas, fórmula
e historial. Exportar CSV usa el horizonte seleccionado. El menú
Horizontes visibles solo controla qué filas se muestran.

El bot abre dos WebSockets: profundidad cada 100 ms y operaciones agregadas.
Empieza a escuchar antes de pedir una foto REST de profundidad. Comprueba
la secuencia de los cambios y vuelve a sincronizar si detecta un salto.
La pantalla se refresca hasta cinco veces por segundo. El reloj del equipo
debe estar sincronizado, porque se usa para detectar retrasos en los datos.

Cada lado muestra hasta 12 niveles visibles y hasta tres cercanos que
desaparecieron durante la ventana. Se ordenan por distancia al punto medio.
La columna Ejecutado suma las cantidades negociadas en el precio durante
los últimos cinco segundos. El residual es cantidad final menos inicial más
cantidad ejecutada. Incluye reposición, cancelaciones y diferencias de
sincronización. No identifica individualmente cuál de ellas ocurrió.

La estrategia recorre todos los niveles registrados en el libro y los
precios ejecutados en la ventana reciente, incluso cuando un nivel
ejecutado ya desapareció. Pondera más los niveles cercanos. Distingue la
cantidad aún visible del volumen ejecutado por compras y ventas agresivas.
La presión por nivel se combina con pivotes confirmados de intervalos
cerrados de 30 segundos y con POC y área de valor del perfil de volumen.
Este perfil usa ejecuciones recibidas de hasta cinco minutos. Su cobertura
puede ser menor en el arranque o en REST, que dispone de hasta 1000
ejecuciones recientes. Los tres pesos nuevos parten de valores iniciales
positivos y Huber puede ajustarlos por moneda, fuente y horizonte.
Las fórmulas anteriores recuperan sus pesos e inician otra validación.

El modelo predice un retorno porcentual con
una regresión lineal sobre desequilibrio en tres bandas de distancia,
flujo agresor, cambio de cantidades visibles, spread y retorno reciente.
Congela las variables y los pesos de cada predicción. Tras cinco segundos
y un margen de recepción de 400 ms, compara con el último precio negociado
hasta el instante objetivo, según el reloj de Binance. Si el dato de precio
distaba más de 1,2 s del objetivo, descarta la muestra. También se descartan
las muestras pendientes cuando hay desconexión o retraso de profundidad.

Durante el aprendizaje, cualquier residuo medible puede actualizar los pesos
con descenso de gradiente normalizado y pérdida de Huber. Un error superior al 0,5 % también amplía
la ventana histórica, hasta el límite. Después de diez ajustes empieza un
bloque de validación de 30 muestras con los pesos fijos. Se confirma si al
menos 29 errores quedan por debajo del 0,5 %, la media queda por debajo de
ese umbral y el error medio mejora el de pronosticar precio sin cambio en las
mismas muestras. Si el error supera el umbral o el bloque no supera la
referencia, el bot vuelve a aprender.

La pestaña muestra error medio, P95 de hasta las últimas 1.000 muestras
válidas, porcentaje bajo el objetivo, precisión de dirección cuando el
precio cambió y error de la referencia. Puedes exportar las muestras de la
sesión, incluidas las descartadas, junto con sus variables y pesos.
La fórmula confirmada se abre automáticamente en pantalla. El bot guarda
en disco los pesos, la versión y el tamaño de la ventana cuando cambian o
se confirma la fórmula. Conserva la última fórmula confirmada por separado.
Al volver a analizar la misma moneda y fuente, recupera la última fórmula
completa; el bloque de validación vuelve a cero. En Windows, los archivos
quedan en %LOCALAPPDATA%/GH_Parabolico/formulas_libro_5s. En otros sistemas,
quedan en ~/.local/share/GH_Parabolico/formulas_libro_5s.
Exporta el CSV antes de cerrar si quieres conservar todas las muestras.

Se verificó en reproducción la secuencia del libro, el pronóstico, la
evaluación de 5 s y el ajuste. La conexión directa a Binance fue rechazada
en el entorno de pruebas, así que el flujo real queda por verificar desde
el equipo donde se ejecute el bot.

## Arranque inmediato y ampliación del contexto

Con el WebSocket sincronizado, el pronóstico empieza cuando llega una
operación suficientemente reciente. Ya no espera completar cinco segundos
de historial inicial. Si el flujo falla o deja de producir muestras válidas,
el bot mide temporalmente el punto medio del BID y ASK con dos fotos REST
actuales separadas por unos cinco segundos. Las dos fotos deben tener marcas
de tiempo recientes de Binance. Esta modalidad tiene su propio modelo y
estadísticas, y omite los consumos que requieren WebSocket.

Cada error mayor de 0,5 % ajusta el modelo y amplía la cantidad de operaciones
históricas solicitadas: 50, 100, 200, 400, 800 y 1.000. Al llegar al máximo,
continúa con datos recientes y sigue ajustando los pesos cuando corresponde.
El historial aporta contexto anterior al pronóstico. El precio posterior
siempre se mide con otra observación. El CSV separa fuente, ventana solicitada
y horizonte de medición. La moneda permanece fija durante la sesión.

## Corrección de cálculos

La variación del libro compara la banda de precios cubierta por ambas fotos.
Así incorpora niveles nuevos y retirados dentro de esa banda. El historial
de operaciones se refresca en WebSocket al ampliar la ventana y, mientras
haya pronósticos, aproximadamente cada 15 segundos. Un pronóstico toma
una observación nueva después de la descarga bloqueante.

El modo REST mide el intervalo con las marcas de Binance de las dos fotos.
La actualización de pesos compara el retorno observado completo con el
retorno lineal antes del recorte. Para cada peso aplica
`0,35 × x_i × limitar(retorno observado − retorno lineal, −0,5, +0,5) / (1e-12 + suma(x_j²))`.
El delta de Huber de 0,5 puntos porcentuales limita el gradiente de cada
muestra. El pronóstico emitido conserva el rango de ±2 %. El error de
exactamente 0,5 % queda en el umbral.

Se conserva el formato de fórmulas guardadas. Dado que se corrigió el
cálculo de una de las variables, los pesos antiguos se recuperan y se
evalúan de nuevo con el bloque de validación vacío.

## Validación de mensajes y recuperación

Las cotizaciones con precios o cantidades inválidos se descartan. El libro
rechaza un mensaje con hora anterior a la última aplicada, sin modificar
niveles parcialmente. Si llegan ejecuciones fuera de orden, el precio real
se elige por el instante de Binance, hasta el horizonte de la predicción.

Si los datos de la fórmula más reciente no son utilizables, se intenta
recuperar la última confirmada del mismo archivo. Cuando todo el archivo
es ilegible, esa fuente se mantiene en pausa y el bot puede seguir con la
otra fuente. Los archivos dañados no se sobrescriben con pesos en cero.

## Horizontes de 10, 15 y 30 segundos

Los horizontes usan la misma moneda fija y las mismas conexiones del
libro en vivo. Cada uno aprende con su propio precio objetivo a 10, 15 o 30 segundos. Cada
horizonte mantiene sus pesos, estadísticas, validación contra precio sin
cambio y CSV por separado. No se copian pesos entre horizontes.
Los archivos previos de 5 s conservan su nombre y siguen siendo compatibles.
Los de 10, 15 y 30 s terminan en _10s.json, _15s.json y _30s.json, respectivamente, en la misma carpeta de fórmulas.

En WebSocket los ciclos pueden solaparse: cada pronosticador comienza otro
ciclo al terminar el suyo. En respaldo REST se comparte la foto inicial,
se mide a 5, 10, 15 y 30 s, y luego empieza el siguiente grupo.
Pausar todos o Reanudar todos controla la conexión compartida.

## Horizontes de 60, 120, 180 y 300 segundos

Cada horizonte mantiene su modelo y sus ciclos independientes. WebSocket
comparte los flujos del símbolo seleccionado. El respaldo REST comparte
capturas del mismo símbolo entre todos los horizontes. El vencimiento de
300 s se mide desde el inicio de su propio ciclo.

## Auditoría del intervalo de evaluación

El error se expresa como valor absoluto de (pronóstico menos precio
observado) dividido por el precio observado, en porcentaje. La referencia
usa el precio inicial como pronóstico y el mismo precio observado.
En WebSocket se conserva la hora de la operación que se usó, que puede
preceder ligeramente al plazo objetivo. En REST la espera local se
programa con reloj monotónico y el intervalo se valida con los tiempos
de las fotos reportados por Binance. El CSV guarda por separado el plazo
previsto, la marca de tiempo del precio observado y el intervalo real.
Una muestra descartada carece de precio observado, intervalo real y error.

## Laboratorio de pronósticos

La pestaña recolecta datos con la moneda de Libro en vivo. Muestrea el libro
por segundos y emite comparaciones de 180 s y 300 s cada 30 segundos cuando
reúne una ventana de 60 observaciones. Mide el error al vencimiento de la
referencia sin cambio y de Huber sobre los mismos datos. Marca por separado
los cruces del objetivo Huber observados en el muestreo y el retorno teórico
al vencimiento tras comisiones y spread si se introduce la tarifa por lado.
REST utiliza capturas del libro y tiene menor resolución que WebSocket.

El botón Entrenar y comparar LSTM usa los datos guardados por moneda, fuente
y horizonte. Requiere PyTorch en el mismo Python que abre el bot y al menos
120 muestras por horizonte. En Windows, puede instalarse con
`py -3 -m pip install torch`. La LSTM se evalúa en dos tramos cronológicos
posteriores al entrenamiento, con separación entre ventanas. El resultado
compara los tres modelos sobre las mismas muestras de prueba. La LSTM es
experimental y no controla las señales ni las órdenes del bot.

## Simulación Real

La pestaña usa únicamente las cotizaciones públicas que recibe Libro en vivo
para su moneda seleccionada. Configura un horizonte, el nominal ficticio,
la comisión por lado y el stop porcentual. Iniciar simulación habilita las
entradas ficticias. Se simula una posición a la vez con un pronóstico vigente.
El TP se toma del pronóstico y el SL se calcula desde el precio de entrada.

El largo entra al ask y sale al bid. El corto entra al bid y sale al ask.
El resultado neto en USDT descuenta las dos comisiones sobre sus nominales
respectivos. Registra objetivo, stop o vencimiento en el historial de sesión.
Si se interrumpe el flujo durante una posición, la marca sin evaluación.
Pausar entradas conserva el seguimiento de la posición abierta.

Usa las mejores cotizaciones observadas. Los toques entre capturas pueden
pasar inadvertidos, sobre todo en REST. La simulación no modela el impacto
del nominal en la profundidad, la financiación ni los llenados parciales.
No usa las credenciales ni envía órdenes al mercado o a Demo.
