# Entrenamiento continuo de Similares a LTC

Al pulsar INICIAR en el escáner, la pestaña ENTRENAMIENTO LTC comienza
automáticamente. DETENER ENTRENAMIENTO pausa las solicitudes nuevas y
las actualizaciones de pesos. Una solicitud ya en curso puede acabar.
REANUDAR ENTRENAMIENTO continúa con las simulaciones pendientes. El
entrenador espera nuevos candidatos si el escáner está detenido.
Al cerrar la aplicación, el entrenamiento termina y se recupera al
iniciar de nuevo el escáner. El estado se guarda localmente en
GH_Parabolico/entrenamiento_ltc_v1.json dentro de LOCALAPPDATA en Windows
o ~/.local/share en otros sistemas.

## Preparación de candidatos

Se toman los resultados vigentes LONG y SHORT de Similares a LTC. Una
tarea en segundo plano revisa hasta un candidato nuevo cada 30 segundos.
El perfil utiliza operaciones agregadas públicas de Binance Futures,
24 intervalos de precio, POC y área de valor del 70 %. Usa los 30
minutos terminados en el último cierre de 5m. La descarga tiene un
límite de cuatro páginas por candidato. Si el perfil queda incompleto,
el candidato de esa vela se omite.

Se evalúa un pivote confirmado de 5m en la dirección del candidato, su
proximidad al perfil y la confirmación del retroceso en 3m. El stop se
coloca fuera del pivote o extremo del retroceso. Se descartan stops
demasiado cerca en relación con el ATR y configuraciones con beneficio
neto inferior al riesgo. Dos lecturas del libro usadas antes de decidir
aportan spread, desequilibrio y profundidad visible de los primeros
diez niveles. La profundidad no garantiza una ejecución.

## Descenso de gradiente

Por cada candidato admitido se simulan dos entradas (confirmación o
retroceso de 0,25 ATR) y dos objetivos (zona siguiente o un TP al 85 %
de la distancia). El nominal del resultado se expresa en puntos básicos.
La simulación comienza en la siguiente apertura de 3m posterior a la
observación del libro y termina a más tardar a los 30 minutos. El
retroceso dispone de tres velas para ejecutarse. Se restan 14 pb y el
spread observado como supuesto de ejecución. El modelo aplica una
resolución conservadora cuando ambas barreras se tocan en la misma
vela y se ignora cuál ocurrió primero.

Una vez disponibles las velas cerradas del episodio, se calcula el error
del retorno, la pérdida cuadrática y un paso de descenso de gradiente
regularizado. Se entrenan además dos clasificadores logísticos con
pérdida de entropía cruzada usando la variante de confirmación con zona
siguiente. Uno usa 1 para subida y 0 para bajada al final del horizonte;
el otro usa 1 para TP primero y 0 para SL primero. Los empates y los
vencimientos quedan fuera de su etiqueta correspondiente. Los pesos y
las simulaciones pendientes se conservan entre sesiones.

La pestaña muestra Esperar mientras ninguna variante tenga al menos 30
cierres, media neta positiva y estimación positiva con los datos de la
configuración. Este criterio es experimental y no sustituye la validación
independiente. El modelo parte sin muestras de libro históricas y aprende
de observaciones futuras. Usa APIs públicas de lectura y simula todas las
entradas y salidas. No envía órdenes.

## Arranque con datos pasados

Cuando aparece el primer candidato vigente, el bot elige el mejor
clasificado de Similares a LTC y estudia esa moneda. Descarga velas
públicas cerradas en 3m y 5m. Empieza con 30 días y, si faltan episodios,
amplía a 90 y 180 días reutilizando los datos descargados. Conserva el
informe y puede actualizarlo al día siguiente con un candidato vigente.

Se repiten ocho pasadas de descenso de gradiente con la parte inicial
del historial y se reserva el 30 % más reciente para probar el modelo
con pesos congelados. Los episodios que cruzan el corte se excluyen.
El informe muestra confirmaciones, ejecuciones, retorno acumulado en
puntos básicos, pérdida de ajuste y comparación con la estrategia fija
de confirmación y objetivo siguiente. Esperar equivale a cero retorno.
La prueba exige 20 cierres de ajuste por variante para usarla y 10
ejecuciones del modelo para considerar interpretable el resultado.

El perfil histórico aproxima la distribución de volumen con el precio
típico y el volumen de velas de 5m. El coste total supuesto es 16 pb.
Como falta el libro histórico, los pesos de ese estudio se guardan
por separado de los pesos que aprenden con observaciones del libro real.
La pestaña mantiene ambos resultados visibles para evaluar su utilidad.
