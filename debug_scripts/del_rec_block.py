import io

path = r"D:\TestScript\testhub_platform-dev\frontend\src\views\ui-automation\test-cases\TestCaseManager.vue"

with io.open(path, "r", encoding="utf-8") as f:
    lines = f.readlines()

# 0-indexed boundaries: original 1-indexed lines 1313..1822
start = 1313 - 1  # 1312
end = 1822        # slice end exclusive -> 1-indexed 1822 inclusive (closing })

first = lines[start].rstrip("\n")
last = lines[end - 1].rstrip("\n")
print("FIRST:", repr(first))
print("LAST:", repr(last))

assert first.startswith("const generateRecordingScript"), f"unexpected first line: {first!r}"
assert last.strip() == "}", f"unexpected last line: {last!r}"

del lines[start:end]

with io.open(path, "w", encoding="utf-8") as f:
    f.writelines(lines)

print("Deleted lines 1313-1821 (1-indexed). New total lines:", len(lines))
