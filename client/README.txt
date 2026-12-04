UPLOADING DATA BY SCRIPT
================================================================================

Run all commands on your own computer, in the project folder. You need Python 3.8
or newer and an administrator login of the portal.


1. CHECK THAT THE PORTAL ANSWERS
--------------------------------------------------------------------------------

    curl.exe https://<your-domain>/api/health

Expected answer:  {"ok":true}


2. REGISTER ELECTRODES, SETUP AND SAMPLE
--------------------------------------------------------------------------------

Do this only when you have new ones.

  1. Open client/register_basics.py and set URL, USER and the values.
  2. Run it:

         python client\register_basics.py

  3. Note the sample_id and setup_id it prints.

Each run adds new rows. If it stops halfway, remove the blocks that already
succeeded and type their IDs in by hand before running it again.


3. PREPARE A MEASUREMENT FOLDER
--------------------------------------------------------------------------------

Put your CV files and a file named runs.csv in one folder.

runs.csv has a header line and then one line per measurement:

    file,sample_id,setup_id,technique,instrument,operator,experiment_date,scan_rate_mv_s,potential_min_v,potential_max_v,num_cycles,ir_compensation_ohm
    run1.txt,2,2,CV,Autolab,AB,2026-12-01,50,-0.2,0.6,3,0

  * operator may be empty. rotation_rate_rpm and metadata columns are optional.
  * Dates are YYYY-MM-DD; decimals use "."
  * Do not add a data_file_id column.

Each CV file has two columns, potential (V) then current (A), in the order
measured. One header line is optional:

    V,A
    -0.200,1.52e-06
    -0.190,1.61e-06


4. UPLOAD
--------------------------------------------------------------------------------

  1. Open client/upload_runs.py and set URL, USER and FOLDER.
  2. Run it:

         python client\upload_runs.py

  3. Each file should print OK.

If a file prints FAILED, fix it and run the script again. Finished files are
skipped. Keep the uploaded.json file the script writes in your folder; delete it
only if you reset the database.


5. CHECK THE RESULT
--------------------------------------------------------------------------------

Open https://<your-domain>/ and select measurements or cv_points.


ERRORS
--------------------------------------------------------------------------------

+------------------+-----------------------------------------------------------+
| Message          | Fix                                                       |
+------------------+-----------------------------------------------------------+
| HTTP 401         | Wrong username or password                                |
| HTTP 429         | Too many failed logins; wait 15 minutes                   |
| HTTP 409         | A file with this name was uploaded before; check it is    |
|                  | not the same data                                         |
| HTTP 422         | Missing value, wrong column name, bad CV line, or the     |
|                  | data file already has points                              |
| HTTP 400         | The database refused a value, for example a sample_id     |
|                  | that does not exist                                       |
| HTTP 413         | File too large (limit API_MAX_MB)                         |
| Connection or    | Repeat step 1                                             |
| certificate error|                                                           |
+------------------+-----------------------------------------------------------+
