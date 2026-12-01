import pandas as pd

df = pd.read_csv('/Users/noahlorin/VS Code/Resonance/Resonance - graduate preparation data/claims_history.csv')
print(df.head())
print()
first_claim = df.iloc[0]
print(first_claim)