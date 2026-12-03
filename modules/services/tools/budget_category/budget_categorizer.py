from langchain.chains.llm import LLMChain
from langchain_community.vectorstores import FAISS

from modules.services.common import create_few_shot_prompt_template, create_example_selector
from .examples import budget_category_examples
from .prompt import BUDGET_CATEGORY_PROMPT
from modules.services.llm import chat_model, embeddings


class BudgetCategorizer:
    def __init__(self, MODEL_NAME, TEMPERATURE):
        self.llm = chat_model(MODEL_NAME, temperature=TEMPERATURE)
        self.BUDGET_CATEGORY_PROMPT_TEMPLATE = create_few_shot_prompt_template(
            create_example_selector(budget_category_examples, embeddings, FAISS, 2, ["input"]),
            "User: {input}\nAI: {answer}",
            BUDGET_CATEGORY_PROMPT,
            "User: {input}\nAI: ",
            ["input"]
        )
        self.chain = self.BUDGET_CATEGORY_PROMPT_TEMPLATE | self.llm

    def execute(self, user_input: str) -> str:
        ans = self.chain.invoke({"input": user_input})
        return ans.content
