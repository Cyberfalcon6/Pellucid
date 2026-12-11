import importlib.util, json, sys
spec = importlib.util.spec_from_file_location('ebm_receipt_data', sys.argv[1])
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
cases, js = json.load(open(sys.argv[2])), json.load(open(sys.argv[3]))
bad = 0
for i, (c, j) in enumerate(zip(cases, js, strict=True)):
    p = json.loads(json.dumps(m.build_ebm_receipt(c)))
    for k in sorted(set(p) | set(j)):
        if p.get(k) != j.get(k):
            bad += 1
            if bad < 10:
                print('DIFF case', i, k, 'py=', p.get(k), 'js=', j.get(k))
print(f'{len(cases)} cases, {bad} differences')
sys.exit(bool(bad))
