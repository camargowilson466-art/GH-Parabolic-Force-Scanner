"""Optional offline LSTM comparison. Live forecasts do not depend on PyTorch."""
from collections import deque


def compare(rows, horizon):
    rows = sorted(deque(rows,maxlen=3000),key=lambda row: row['t'])
    if len(rows)<120:
        return f'{horizon//1000} s · {len(rows)}/120 muestras para empezar'
    try:
        import torch
        from torch import nn
    except ImportError as exc:
        raise ImportError('Instala PyTorch en el Python del bot (py -3 -m pip install torch) para entrenar la LSTM.') from exc

    class Model(nn.Module):
        def __init__(self, dimensions):
            super().__init__()
            self.sequence = nn.LSTM(dimensions,16,batch_first=True)
            self.output = nn.Linear(16,1)

        def forward(self, batch):
            values,_ = self.sequence(batch)
            return self.output(values[:,-1]).squeeze(-1)

    x = torch.tensor([row['sequence'] for row in rows],dtype=torch.float32)
    targets = torch.tensor([100*(r['actual']-r['start'])/r['start'] for r in rows],dtype=torch.float32)
    scores = []
    splits = (len(rows)*3//5,len(rows)*4//5,len(rows))
    for start, stop in zip(splits,splits[1:]):
        train = [i for i,row in enumerate(rows[:start]) if row['end']<rows[start]['t']-65000]
        if len(train)<32:
            continue
        train_x,train_y = x[train],targets[train]
        mean = train_x.mean((0,1))
        sd = train_x.std((0,1),unbiased=False).clamp_min(1e-6)
        train_x = ((train_x-mean)/sd).clamp(-10,10)
        model = Model(x.shape[-1])
        optimizer = torch.optim.Adam(model.parameters(),lr=.003)
        loss = nn.HuberLoss(delta=.5)
        for _ in range(8):
            for features,actual in zip(train_x.split(32),train_y.split(32)):
                optimizer.zero_grad()
                loss(model(features),actual).backward()
                optimizer.step()
        model.eval()
        with torch.no_grad():
            predictions = model(((x[start:stop]-mean)/sd).clamp(-10,10)).clamp(-2,2).tolist()
        for row, move in zip(rows[start:stop],predictions):
            price = row['start']*(1+move/100)
            scores.append(tuple(100*abs(p-row['actual'])/row['actual']
                                for p in (row['start'],row['target'],price)))
    if not scores:
        return f'{horizon//1000} s · datos insuficientes tras separar los tramos'
    baseline,huber,lstm = zip(*scores)

    def describe(values):
        n = len(values)
        return f'media {sum(values)/n:.4f} %, P95 {sorted(values)[(95*n+99)//100-1]:.4f} %'

    return (f'{horizon//1000} s · {len(scores)} pruebas cronológicas comparables\n'
            f'Sin cambio: {describe(baseline)} · Huber: {describe(huber)} · LSTM: {describe(lstm)}')
