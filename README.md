<div align="center">

<img src="logo.png" alt="ZAT AL-EMAD FACTORY" width="180">

# ✂️ Slitra

## ZAT AL-EMAD FACTORY

### Plan your coil cutting with less scrap

**Version 4.1.1** • Windows 10 / 11

[Install](#-install) • [First plan](#-your-first-cutting-plan) • [Stock](#-managing-stock) • [Questions](#-common-questions)

</div>

---

**Slitra helps you plan how to cut a steel coil into strips.** With it you can:

- 📐 Find the ways to cut a coil and see the scrap for each one
- 📄 Print a job order for the machine operator
- 📦 Keep track of your coil stock

## 💻 Install

You need Windows 10 or 11 (64-bit).

1. Get the file `SlitraSetup-4.1.1.exe`.
2. Double-click it and follow the steps. Windows will ask for administrator permission.
3. If Windows shows **"Windows protected your PC"**, make sure the file came from someone you trust, then click **More info → Run anyway**.
4. Open **Slitra** from the desktop or the Start menu.

> [!NOTE]
> The first time you open it, there is no stock and there are no jobs. That is normal.

## 🚀 Your first cutting plan

### 1. Enter the coil

| Field | What to enter |
|---|---|
| **Material type** | HR, CR, GI, GL, PPCR or CRBA |
| **Consignment** | Filled in for you. You can type your own. |
| **Number of coils** | How many coils you will cut |
| **Coil weight (kg)** | The weight of the coil. For more than one coil, click **Edit...** and enter each weight. |
| **Thickness (mm)** | Coil thickness, up to 12 mm |
| **Coil width (mm)** | Full width of the coil |

### 2. Enter the strips

1. Choose **Strip sizes count** (up to 7 different sizes).
2. Type the width of each size.
3. Set the **Scrap range**: the smallest and largest scrap you accept, in mm.
4. Tick **At least one of each size** if every size must be in the plan.

### 3. Calculate and choose

1. Click **Calculate**.
2. Click a row in the results to see that plan.
3. Click a column title to sort, for example to see the lowest scrap first.

### 4. Make the job order

1. At the top, choose the job order type.
2. Click **Export Job Order** and choose where to save the PDF.

| Type | When to use it |
|---|---|
| **Initial Job Order** | To check the plan. You get a draft PDF and nothing is saved. |
| **Final Job Order** | To run the job. It is saved and gets a job number. |

### 5. After cutting

Click **View Job Orders**, select the job and click **Mark Done**. Only then is the weight taken out of stock. If the job will not be run, click **Cancel Job**.

## 📦 Managing stock

Click **Inventory**.

| I want to | Do this |
|---|---|
| Add new coils | Open the **Receive** tab, enter the coils and click **Add to Stock** |
| See what I have | Open the **Stock** tab and use the search box |
| Take out or return weight | Open the **Withdraw / Return** tab, tick the coils, type the kg and click **Record** |
| Open the list in Excel | On the **Stock** tab, click **Export CSV** |

To plan a job with coils already in stock, click **From stock...** on the main screen.

## 🧰 Useful tools

| Button | What it does |
|---|---|
| **Filter...** | Show only the plans that match your limits |
| **Pin** and **Compare...** | Keep good plans and view them side by side |
| **History** | Go back to an earlier result |
| **Save Preset** / **Load Preset** | Save your inputs and use them again |
| **Clear** | Empty the screen and start again |

Press **F1** to see the keyboard shortcuts.

> [!TIP]
> You can copy a column of weights from Excel and paste it with `Ctrl+V` in the coil weights window.

## ❓ Common questions

**I get no results.**
Make the scrap range wider, check the strip widths, or untick **At least one of each size**.

**It says "Inputs Changed" when I export.**
You changed something after calculating. Click **Calculate** again.

**It says "No Formula Selected".**
Click a row in the results first.

**Will an update delete my data?**
No. Close Slitra and run the new setup. Your stock and jobs stay.

**Where is my data?**
In `C:\ProgramData\Slitra\data`. Slitra makes backups in the `backups` folder there. Copy that folder to a USB drive from time to time.

**Slitra does not open.**
Restart the PC and try again. If it still fails, send this file to support: `%LOCALAPPDATA%\Slitra\slitra.log`

## 📞 Support

Developed by Abdalhamed H. Ahmed
https://github.com/abdalhamedhahmed/Siltra
