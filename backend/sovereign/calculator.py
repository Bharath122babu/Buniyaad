"""Deterministic bounded arithmetic; no eval, names, attributes, or function calls."""
import ast
import math
import operator
from .runtime import ToolFault


OPERATORS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
             ast.Div: operator.truediv, ast.Mod: operator.mod, ast.FloorDiv: operator.floordiv,
             ast.Pow: operator.pow}


def calculate(expression):
    if not isinstance(expression,str) or len(expression)>200:
        raise ToolFault('Arithmetic expression must contain at most 200 characters')
    try:
        tree=ast.parse(expression.strip(),mode='eval')
        if sum(1 for _ in ast.walk(tree))>64: raise ValueError('Expression too complex')
        def check(value):
            if type(value) not in (int,float) or abs(value)>10**100 or not math.isfinite(value):
                raise ValueError('Numeric magnitude exceeds limit')
            return value
        def visit(node):
            if isinstance(node,ast.Constant): return check(node.value)
            if isinstance(node,ast.UnaryOp) and type(node.op) in (ast.UAdd,ast.USub):
                value=visit(node.operand); return check(-value if isinstance(node.op,ast.USub) else value)
            if isinstance(node,ast.BinOp) and type(node.op) in OPERATORS:
                a,b=visit(node.left),visit(node.right)
                if isinstance(node.op,ast.Pow) and abs(b)>100: raise ValueError('Exponent exceeds limit')
                return check(OPERATORS[type(node.op)](a,b))
            raise ValueError('Only numbers and arithmetic operators are allowed')
        return {'expression':expression,'value':visit(tree.body),'method':'bounded deterministic arithmetic'}
    except (SyntaxError,ValueError,OverflowError,ZeroDivisionError,TypeError) as exc:
        raise ToolFault('Invalid arithmetic: '+str(exc)) from exc
