import torch
import torch.nn as nn


class LSTMModel(nn.Module):

    def __init__(
        self,
        input_size=11,
        hidden_size=128,
        num_layers=2,
        dropout=0.2,
        output_size=1,
    ):
        super().__init__()

        # ====================================================
        # LSTM
        # ====================================================
        self.lstm = nn.LSTM(
            input_size=input_size,
            hidden_size=hidden_size,
            num_layers=num_layers,
            batch_first=True,
            dropout=dropout if num_layers > 1 else 0
        )
        self.output_size = output_size

        # ====================================================
        # Attention
        # ====================================================
        self.attention = nn.Sequential(
            nn.Linear(hidden_size, 64),
            nn.Tanh(),
            nn.Linear(64, 1)
        )

        # ====================================================
        # Regression head
        # ====================================================
        self.fc = nn.Sequential(
            nn.Linear(hidden_size, 64),
            nn.ReLU(),
            nn.Dropout(dropout),
            nn.Linear(64, output_size)
        )

    def forward(self, x):

        # x:
        # (batch, sequence_length, input_size)

        # ====================================================
        # LSTM
        # ====================================================
        output, _ = self.lstm(x)

        # output:
        # (batch, sequence_length, hidden_size)

        # ====================================================
        # Attention scores
        # ====================================================
        attention_scores = self.attention(output)

        # (batch, sequence_length, 1)

        attention_weights = torch.softmax(
            attention_scores,
            dim=1
        )

        # ====================================================
        # Weighted sequence representation
        # ====================================================
        context = torch.sum(
            attention_weights * output,
            dim=1
        )

        # context:
        # (batch, hidden_size)

        # ====================================================
        # Regression
        # ====================================================
        y = self.fc(context)

        return y.squeeze(-1) if self.output_size == 1 else y


def build_lstm(horizon, **model_kwargs):
    """Build an LSTM whose output width matches a configured forecast horizon."""
    from preprocessing.forecasting_data import BASE_FEATURES, get_horizon

    model_kwargs.setdefault("input_size", len(BASE_FEATURES))
    model_kwargs.setdefault("output_size", get_horizon(horizon).prediction_length)
    return LSTMModel(**model_kwargs)
