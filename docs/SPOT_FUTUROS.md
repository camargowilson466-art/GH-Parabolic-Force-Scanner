# Confirmación Spot–Futures

En Libro en vivo, selecciona BTCUSDT o un símbolo con el mismo par disponible en Binance Spot. El escáner conserva sus análisis y candidatos. La confirmación intradía se calcula para la moneda seleccionada y el Laboratorio técnico calcula su confirmación para el símbolo de la ventana abierta. Todo usa datos públicos de producción en solo lectura.

## Confirmación intradía

Se toma el punto medio de cada mercado. Con (m) como punto medio y (m_0) como primer punto de referencia a unos cinco segundos, el movimiento en puntos básicos es (10,000(m/m_0-1)). Para las ejecuciones, el delta normalizado es ((C-V)/(C+V)), donde C y V representan el nominal de compras y ventas agresivas en el intervalo. Una señal exige que ambos movimientos alcancen un punto básico en su dirección y que ambos deltas alcancen un 10 % en esa misma dirección. Son parámetros iniciales, pendientes de calibración. Una lectura material contraria se marca como divergente. Si faltan operaciones comparables, algún feed está retrasado o el par no existe, la señal no se autoriza.

El ticker Spot REST carece de hora de bolsa. Se alinea por recepción monotónica y se descartan respuestas lentas y muestras desfasadas. Esto permite comparar ventanas cortas, con resolución limitada para decidir qué mercado se adelantó. Por REST, las ejecuciones de Futures dependen de la actualización del historial. Los cierres técnicos sí se alinean por marca de tiempo de Binance.

## Análisis Técnico y EF

El Laboratorio usa las últimas tres velas de un minuto cerradas para comprobar si cada mercado cerró fuera de su propio rango de la hora anterior, delimitado por doce velas de cinco minutos. Aplica un margen del 10 % del rango verdadero medio de esa estructura. Si ambos confirman, indica qué cierre se observó antes cuando la ventana disponible permite establecerlo.

EF conserva el pronóstico y su vencimiento originales. En el detalle de cada ciclo guarda el estado Spot–Futures al emitirlo. El Laboratorio de Pronósticos conserva también la etiqueta de los pronósticos Huber al iniciar sus ciclos.

## Simulación

La simulación espera la primera cotización posterior a la señal que traiga confirmación. Usa el ask para largos y bid para cortos. Conserva el vencimiento del pronóstico original. El simulador paralelo sin filtro es una referencia independiente que utiliza los mismos parámetros, spread y comisiones. El resumen muestra cierres evaluados, resultado neto y espera media. Las posiciones son ficticias y las estadísticas corresponden a la sesión.
