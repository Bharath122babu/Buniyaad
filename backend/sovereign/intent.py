"""Conservative explicit-operation guards; not a semantic proof of intent."""
import re
FILE=r'(?<![\w/])(?:[\w.-]+[/\\])*[\w-][\w.-]*\.(?:py|js|ts|tsx|jsx|c|h|cpp|hpp|java|rs|go|json|yaml|yml|toml|html|css|sql|sh|md|txt|pdf|docx|xlsx|pptx|png|jpg|jpeg|tif|tiff|csv|log|rst|xml|ini|cfg|ps1|mjs|cjs)(?![\w]|\.[\w])'

def requirements(text):
    # A named-file exclusion is narrower than a global prohibition on edits.
    protected_pattern=r"\b(?:do not|don't|never|without)\s+(?:modify|modifying|edit|editing|change|changing|write|writing|patch|patching)\s+(?:the file\s+)?[`]?("+FILE+r")"
    protected=list(dict.fromkeys(m.group(1).replace('\\','/') for m in re.finditer(protected_pattern,text,re.I)))
    low=re.sub(protected_pattern,'',text,flags=re.I).casefold()
    readonly=bool(re.search(r"\b(?:do not|don't|never|without|no)\s+(?:\w+\s+){0,2}(?:modify|modifying|edit|editing|change|changing|write|writing|patch|patching|fix|fixing|mutate|mutation)\b|\bread[- ]only\b",low))
    explanation=bool(re.match(r'\s*(?:explain|describe|teach|show me how|how (?:do|can|should|would|to))\b',low))
    # An explicit subsequent action is distinct from a request for explanation only.
    if explanation and re.search(r'\b(?:and\s+then|then|and)\s+(?:fix|patch|modify|edit|implement|refactor|change|add|create|write|run|execute)\b',low): explanation=False
    edit=not readonly and not explanation and bool(re.search(r'\b(?:fix|patch|modify|edit|implement|refactor|change|add|create|write)\b',low))
    targets=list(dict.fromkeys(x.replace('\\','/') for x in re.findall(FILE,text,re.I) if x.replace('\\','/') not in protected))
    edit_targets=[]
    for clause in re.split(r'[;\n]|\b(?:and then|then)\b',text,flags=re.I):
        m=re.search(r'\b(?:fix|patch|modify|edit|implement|refactor|change|add|create|write)\b(.*)',clause,re.I)
        if m:
            head=re.split(r'\b(?:using|based on|from|as reference|refer(?:ring)? to|without|do not|don\'t)\b',m.group(1),maxsplit=1,flags=re.I)[0]
            edit_targets.extend(x.replace('\\','/') for x in re.findall(FILE,head,re.I))
    edit_targets=list(dict.fromkeys(x for x in edit_targets if x in targets))
    no_execution=bool(re.search(r"\b(?:do not|don't|never|without)\s+(?:run|running|execute|executing)\b|\bno\s+(?:shell|terminal|execution|tests?)\b",low))
    tests=not explanation and not no_execution and bool(re.search(r'\b(?:run|execute)\b.{0,40}\btests?\b',low))
    # Explicit code evidence, not every occurrence of e.g. 'write a report'.
    code=bool(re.search(r'\b(?:codebase|repository|repo|source code|bug|compiler|function|script)\b',low) or any(not p.lower().endswith(('.pdf','.docx','.xlsx','.pptx','.md','.txt','.png','.jpg','.jpeg','.tif','.tiff','.csv','.log','.rst')) for p in targets))
    artifact=bool(re.search(r'\b(?:create|generate|export|produce|write)\b.{0,100}\b(?:word|excel|powerpoint|docx|xlsx|pptx)\b',low))
    output_targets=[]; formats=set()
    if artifact:
        # Explicit output clauses only; source filenames elsewhere are not output obligations.
        clauses=re.findall(r'\b(?:create|generate|export|produce|write)\b[^.;\n]*(?:\.(?:docx|xlsx|pptx))?',text,re.I)
        for clause in clauses:
            for f in re.findall(FILE,clause,re.I):
                if f.lower().endswith(('.docx','.xlsx','.pptx')) and not re.search(r'\b(?:from|using|based on)\b.*'+re.escape(f),clause,re.I): output_targets.append(f.replace('\\','/'))
            head=re.split(r'\b(?:from|using|based on)\b',clause,flags=re.I)[0].casefold()
            for fmt,words in {'docx':('word','docx'),'xlsx':('excel','xlsx'),'pptx':('powerpoint','pptx')}.items():
                if any(re.search(r'\b'+word+r'\b',head) for word in words): formats.add(fmt)
    return dict(no_execution=no_execution,protected=protected,readonly=readonly,explanation=explanation,edit=edit,targets=targets,edit_targets=edit_targets,tests=tests,code=code,artifact=artifact,output_targets=output_targets,formats=formats)
