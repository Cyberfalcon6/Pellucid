import fs from "fs";
const src = fs.readFileSync(process.argv[2], "utf8");
const { buildEbmReceipt } = await import("data:text/javascript;base64," + Buffer.from(src).toString("base64"));
console.log(JSON.stringify(JSON.parse(fs.readFileSync(0, "utf8")).map(buildEbmReceipt)));
